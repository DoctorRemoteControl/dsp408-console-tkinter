import http.client
import io
import json
import threading
import time
import unittest
from unittest.mock import Mock, patch

from dsp408_controller.browser_service import ConsoleHandler, ConsoleServer
from dsp408_controller.protocol import MINI_FIRMWARE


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
