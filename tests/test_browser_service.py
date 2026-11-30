import http.client
import io
import json
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import Mock, patch

from dsp408_controller.browser_service import ConsoleHandler, ConsoleServer
from dsp408_controller.protocol import MINI_FIRMWARE, encode_frame
from tests.test_session import LoopbackDsp, reply


class BrowserServiceTests(unittest.TestCase):
    def setUp(self):
        self.server = ConsoleServer(grace=0.08)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self.stop)

    def stop(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join()

    def post(self, action, payload, origin=None):
        conn = http.client.HTTPConnection(*self.server.server_address)
        self.addCleanup(conn.close)
        conn.request(
            "POST",
            "/host/" + action,
            json.dumps(payload),
            {
                "Content-Type": "application/json",
                "Origin": origin or self.server.origin,
            },
        )
        response = conn.getresponse()
        return response.status, json.load(response)

    def test_requires_origin_live_tab_and_current_connection(self):
        self.assertEqual(self.post("connect", {}, "http://elsewhere.invalid")[0], 403)
        self.assertEqual(self.post("connect", {})[0], 409)
        tab = self.server.attach("tab-a")
        old = self.server.host.identity
        payload = dict(tab=tab, identity=old, transport="simulation", id=MINI_FIRMWARE[0])
        status, result = self.post("connect", payload)
        self.assertEqual(status, 200)
        self.assertTrue(result["connected"])
        self.assertEqual(self.post("disconnect", dict(tab=tab, identity=old))[0], 409)
        self.assertEqual(self.post("disconnect", dict(tab=tab, identity=result["identity"]))[0], 200)

    def test_closed_browser_socket_stops_get_and_post_without_retrying_the_response(self):
        tab = self.server.attach("browser-test")
        body = json.dumps({"tab": tab}).encode()
        headers = f"Host: {self.server.authority}\r\nOrigin: {self.server.origin}\r\n"
        get = f"GET /?host=desktop HTTP/1.0\r\n{headers}\r\n".encode()
        redirect = f"GET / HTTP/1.0\r\n{headers}\r\n".encode()
        post = (f"POST /host/describe HTTP/1.0\r\n{headers}Content-Type: application/json\r\n"
                f"Content-Length: {len(body)}\r\n\r\n").encode() + body
        for request, send_number, error in (
            (redirect, 1, ConnectionResetError), (get, 2, BrokenPipeError),
            (post, 1, BrokenPipeError), (post, 2, ConnectionAbortedError),
        ):
            with self.subTest(method=request.split()[0], send=send_number, error=error):
                client = Mock()
                client.makefile.return_value = io.BytesIO(request)
                client.sendall.side_effect = [None] * (send_number - 1) + [error(), error()]
                ConsoleHandler(client, ("127.0.0.1", 12345), self.server)
                self.assertEqual(client.sendall.call_count, send_number)

        client = Mock()
        client.makefile.return_value = Mock(wraps=io.BytesIO(post))
        client.makefile.return_value.read.side_effect = ConnectionResetError()
        ConsoleHandler(client, ("127.0.0.1", 12345), self.server)
        client.sendall.assert_not_called()

    def test_dsp_socket_reset_still_reaches_connected_browser(self):
        with patch.object(self.server, "dispatch", side_effect=ConnectionResetError("DSP disconnected")):
            self.assertEqual(self.post("describe", {}), (502, {"error": "DSP disconnected"}))

    def test_last_tab_releases_after_grace_and_reload_keeps_session(self):
        a = self.server.attach("a")
        b = self.server.attach("b")
        self.server.host.connect(dict(transport="simulation", id=MINI_FIRMWARE[0]))
        identity = self.server.host.identity
        self.server.detach(a)
        time.sleep(0.12)
        self.assertEqual(identity, self.server.host.identity)
        self.server.detach(b)
        c = self.server.attach("reload")
        time.sleep(0.12)
        self.assertEqual(identity, self.server.host.identity)
        self.server.detach(c)
        time.sleep(0.2)
        self.assertFalse(self.server.host.describe()["connected"])

    def test_same_firmware_devices_have_independent_state_and_reject_stale_tab_writes(self):
        a = self.server.attach("tab-a")
        b = self.server.attach("tab-b")
        _, idle = self.post("describe", {"tab": a})

        def scoped(tab, state):
            return {"tab": tab, "deviceId": state.get("deviceId"), "identity": state["identity"]}

        def connect(state, label):
            status, connected = self.post("connect", dict(scoped(b, state), transport="simulation",
                                                         id=MINI_FIRMWARE[0], label=label))
            self.assertEqual(status, 200)
            return connected

        def request(scope, op, body=None):
            return self.post("request", dict(scope, operation=op, method="POST" if body else "GET",
                                             body=body or {}))

        left = connect(idle, "Left DSP")
        left_scope = scoped(a, left)
        self.assertEqual(self.post("describe", {"tab": a})[1]["identity"], left["identity"])
        _, left_status = request(left_scope, "status")
        right = connect(left, "Right DSP")
        right_scope = scoped(b, right)
        self.assertNotEqual(left["deviceId"], right["deviceId"])
        self.assertNotEqual(left["identity"], right["identity"])
        status, devices = self.post("devices", {"tab": b})
        self.assertEqual(status, 200)
        self.assertEqual(
            [(d["id"], d["label"], d["transport"], d["connected"], d["firmware"]) for d in devices],
            [(left["deviceId"], "Left DSP", "simulation", True, MINI_FIRMWARE[0]),
             (right["deviceId"], "Right DSP", "simulation", True, MINI_FIRMWARE[0])],
        )
        for device in devices:
            status, sample = self.post("device-meters", {"tab": a, "id": device["id"]})
            self.assertEqual(status, 200)
            self.assertEqual([c["id"] for c in sample["channels"]],
                             ["InA", "InB", "InC", "InD", "Out1", "Out2", "Out3", "Out4"])
        self.assertEqual(self.post("device-meters", {"id": left["deviceId"]})[0], 409)
        self.assertEqual(self.post("device-meters", {"tab": a, "id": "missing"})[0], 404)
        _, right_status = request(right_scope, "status")
        write = {"channel": "Out1", "value": "on", "settings_version": left_status["settings_version"]}
        self.assertEqual(left_status["settings_version"], right_status["settings_version"])
        self.assertEqual(request(left_scope, "mute", write)[0], 409)
        self.assertEqual(request(dict(right_scope, deviceId=left["deviceId"]), "mute", write)[0], 409)
        self.assertFalse(request(right_scope, "status")[1]["channels"][4]["muted"])
        status, selected = self.post("select", dict(right_scope, id=left["deviceId"]))
        self.assertEqual(status, 200)
        self.assertEqual(request(left_scope, "mute", write)[0], 409)
        self.assertEqual(selected["deviceId"], left["deviceId"])
        self.assertNotEqual(selected["identity"], left["identity"])
        selected_left = scoped(b, selected)
        self.assertFalse(request(selected_left, "status")[1]["channels"][4]["muted"])
        self.assertEqual(request(selected_left, "mute", write)[0], 200)
        self.assertTrue(request(selected_left, "status")[1]["channels"][4]["muted"])
        status, selected = self.post("disconnect", selected_left)
        self.assertEqual(status, 200)
        self.assertEqual(selected["deviceId"], right["deviceId"])
        self.assertEqual(request(right_scope, "mute", write)[0], 409)
        self.assertFalse(request(scoped(b, selected), "status")[1]["channels"][4]["muted"])
        resumed = connect(selected, "Left DSP")
        self.assertEqual(resumed["deviceId"], left["deviceId"])
        self.assertNotEqual(resumed["identity"], selected_left["identity"])
        self.assertEqual(request(selected_left, "mute", write)[0], 409)
        self.assertTrue(request(scoped(b, resumed), "status")[1]["channels"][4]["muted"])

    def test_last_tab_releases_every_device(self):
        tab = self.server.attach("tab")
        self.server.host.connect(dict(transport="simulation", id=MINI_FIRMWARE[0]))
        self.server.host.connect(dict(transport="simulation", id=MINI_FIRMWARE[1]))
        self.assertEqual(len(self.post("devices", {"tab": tab})[1]), 2)
        self.server.detach(tab)
        time.sleep(0.2)
        self.assertEqual(self.post("devices", {"tab": self.server.attach("return")})[1], [])

    def test_meter_polls_do_not_wait_for_a_different_device_and_failure_is_isolated(self):
        tab = self.server.attach("tab")

        def connect(peer, label):
            address, port = peer.server_address
            return self.server.host.connect(dict(transport="tcp", address=address, port=port, label=label))

        def meters(device):
            return self.post("device-meters", {"tab": tab, "id": device["deviceId"]})

        entered, release = threading.Event(), threading.Event()

        def wait(timeout):
            entered.set()
            return release.wait(timeout)

        with LoopbackDsp("FIR408 V0113P") as left_peer, LoopbackDsp("FIR408 V0113P") as right_peer:
            left, right = connect(left_peer, "Left"), connect(right_peer, "Right")
            self.assertEqual(connect(right_peer, "Right")["identity"], right["identity"])
            left_peer.reply_gates[(0x40, ())] = Mock(wait=wait)
            with ThreadPoolExecutor(max_workers=2) as worker:
                pending = worker.submit(meters, left)
                try:
                    self.assertTrue(entered.wait(2))
                    status, sample = worker.submit(meters, right).result(timeout=1)
                    self.assertEqual(status, 200)
                    self.assertIsNotNone(sample["recorded_at"])
                    self.assertFalse(pending.done())
                finally:
                    release.set()
                self.assertEqual(pending.result(timeout=2)[0], 200)

            left_peer.reply_overrides[(0x40, ())] = encode_frame(reply(0x40, b""))
            self.assertEqual(meters(left)[0], 502)
            self.assertEqual(meters(right)[0], 200)
            self.assertEqual([d["id"] for d in self.post("devices", {"tab": tab})[1]], [right["deviceId"]])
            self.assertEqual(self.post("describe", {"tab": tab})[1]["identity"], right["identity"])
