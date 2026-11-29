import hashlib
import json
import unittest
from importlib.resources import files


class ConsoleBundleTests(unittest.TestCase):
    def test_packaged_console_matches_its_manifest(self):
        web = files("dsp408_controller").joinpath("web")
        manifest = json.loads(web.joinpath("console-ui.json").read_bytes())
        self.assertRegex(manifest["revision"], r"\A[0-9a-f]{40}\Z")
        self.assertTrue(web.joinpath("console-adapter.js").is_file())
        shared = {entry.name for entry in web.iterdir()} - {"console-ui.json", "console-adapter.js"}
        digests = manifest["sha256"]
        self.assertIn("index.html", digests)
        self.assertEqual(shared, set(digests))
        for name, digest in digests.items():
            with self.subTest(asset=name):
                self.assertEqual(hashlib.sha256(web.joinpath(name).read_bytes()).hexdigest(), digest)
