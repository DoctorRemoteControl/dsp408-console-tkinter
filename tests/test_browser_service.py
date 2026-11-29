import http.client
import json
import threading
import time
import unittest

from dsp408_controller.browser_service import ConsoleServer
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
