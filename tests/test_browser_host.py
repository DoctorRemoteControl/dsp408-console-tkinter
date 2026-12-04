import tempfile
import unittest
from datetime import UTC, datetime
from pathlib import Path
from struct import pack

from dsp408_controller.browser_host import BrowserHost, HostError
from dsp408_controller.link_groups import LinkEditStore
from dsp408_controller.protocol import DspError, MINI_FIRMWARE
from tests.test_fir_export import RAW_VALUES, window_data
from tests.test_session import LoopbackDsp


class BrowserHostTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.host = BrowserHost(LinkEditStore(Path(self.folder.name)))
        self.addCleanup(self.host.disconnect)

    def test_simulator_stale_and_model_isolation(self):
        self.host.connect({"transport": "simulation", "id": MINI_FIRMWARE[0]})
        desc = self.host.describe()
        self.assertEqual(desc["outputs"], ["Out1", "Out2", "Out3", "Out4"])
        before = self.host.read("presets-json", {})
        request = {"slot": "U02", "name": "Bühne €", "revision": str(before["simulation_revision"])}
        self.host.write("simulation-store", request)
        with self.assertRaises(HostError):
            self.host.write("simulation-store", request)
        self.host.disconnect()
        self.host.connect({"transport": "simulation", "id": MINI_FIRMWARE[1]})
        self.assertFalse(self.host.read("presets-json", {})["slots"][1]["available"])
        self.host.disconnect()
        self.host.connect({"transport": "simulation", "id": MINI_FIRMWARE[0]})
        self.assertEqual(self.host.read("presets-json", {})["slots"][1]["name"], "Bühne €")

    def test_fir_backup_reads_the_live_stored_filename_and_coefficients(self):
        with LoopbackDsp("FIR408 V0113P") as peer:
            self.connect_peer(peer)
            for index, channel, address, name in (
                (0, "InA", 1460, b"Low A"),
                (1, "InB", 1468, b""),
                (11, "Out8", 1548, b"High 8"),
            ):
                with self.subTest(channel=channel):
                    peer.dsp.config_overrides[address] = name.ljust(8, b"\x00")
                    peer.dsp.fir_window_data = window_data(index)
                    result = self.host.read("fir-backup", {"channel": channel})
                    self.assertEqual((result["firmware"], result["channel"], result["name"]),
                                     ("FIR408 V0113P", channel, name.decode()))
                    self.assertEqual(pack("<512f", *result["coefficients"]), RAW_VALUES)
            self.assertFalse(peer.dsp.received_write)

    def test_fir_backup_reports_an_empty_first_window_as_unavailable(self):
        with LoopbackDsp("FIR408 V0113P") as peer:
            self.connect_peer(peer)
            peer.dsp.fir_window_data = {0: b"\xff" * 52}
            with self.assertRaises(HostError) as raised:
                self.host.read("fir-backup", {"channel": "InA"})
            self.assertEqual(raised.exception.status, 409)

    def test_meter_poll_observes_settings_changes_from_a_second_tab(self):
        self.host.connect({"transport": "simulation", "id": MINI_FIRMWARE[0]})
        status = self.host.read("status", {})
        sim_meters = self.host.read("meters", {})
        self.assertIsNone(sim_meters["recorded_at"])
        self.assertEqual(sim_meters["settings_version"], status["settings_version"])
        changed = self.host.write(
            "mute", {"channel": "Out1", "value": "on", "settings_version": status["settings_version"]}
        )
        self.assertEqual(self.host.read("meters", {})["settings_version"], changed["settings_version"])
        self.assertNotEqual(changed["settings_version"], status["settings_version"])
        directory = self.host.read("presets-json", {})
        self.host.write("simulation-recall", {"slot": "F00", "revision": str(directory["simulation_revision"])})
        self.assertNotEqual(self.host.read("meters", {})["settings_version"], changed["settings_version"])
        self.assertFalse(self.host.read("status", {})["channels"][4]["muted"])

    def test_real_session_status_scoped_readback_and_stale_draft(self):
        with LoopbackDsp("FIR408 V0113P") as peer:
            address, port = peer.server_address
            self.host.connect(dict(transport="tcp", address=address, port=port))
            before = datetime.now(UTC)
            meters = self.host.read("meters", {})
            self.assertIn("editor_level_db", meters["channels"][0])
            meter_time = datetime.fromisoformat(meters["recorded_at"])
            self.assertGreaterEqual(meter_time, before)
            self.assertLessEqual(meter_time, datetime.now(UTC))
            desc = self.host.describe()
            self.assertEqual(desc["outputs"][-1], "Out8")
            self.assertIn("Out8", desc["readChannels"]["fir-backup"])
            row = self.host.read("status", {})
            body = dict(channel="Out8", value="-24.3", settings_version=row["settings_version"])
            result = self.host.write("gain", body)
            self.assertTrue(result["ok"])
            self.assertEqual(result["outcome"], "verified")
            self.assertEqual(result["readback"], {"id": "Out8", "gain_db": -24.5})
            self.assertIn((0x34, (11, 71, 0)), peer.dsp.requests)
            with self.assertRaises(HostError):
                self.host.write("gain", body)
            actual = self.host.read("channel-status", {})["channels"][-1]
            self.assertEqual(actual["gain_db"], -24.5)
            self.assertEqual(len(self.host.read("peq-json", {"channel": "Out8"})["bands"]), 9)
            self.host.disconnect()

    def test_crossover_read_observes_external_edits_and_invalidates_the_reviewed_revision(self):
        from tests.test_session import set_unlinked_classic_crossovers

        with LoopbackDsp("DSP408 V0104") as peer:
            set_unlinked_classic_crossovers(peer.dsp)
            # The Out2 pair spans two configuration blocks.
            peer.dsp.config_overrides[698] = pack("<HHBB", 100, 214, 0, 13)
            address, port = peer.server_address
            self.host.connect(dict(transport="tcp", address=address, port=port))
            first = self.host.read("crossovers-json", {})
            self.assertEqual(first["outputs"][1]["hp"]["frequency_raw"], 100)
            peer.dsp.config_overrides[698] = pack("<HHBB", 170, 214, 10, 13)
            second = self.host.read("crossovers-json", {})
            self.assertEqual(second["outputs"][1]["hp"]["frequency_hz"], 1000)
            self.assertEqual(second["outputs"][1]["hp"]["mode"], "lr24")
            self.assertNotEqual(second["settings_version"], first["settings_version"])
            with self.assertRaises(HostError):
                self.host.write("crossover", dict(channel="Out2", value="hp", arg1="500", arg2="bw24",
                                                  settings_version=first["settings_version"]))
            self.assertFalse(peer.dsp.received_write)
            self.host.disconnect()

    def test_compact_topology_physical_ids_and_usb_permissions(self):
        with LoopbackDsp("DSP204 V0104") as peer:
            self.host.connect(
                dict(transport="tcp", address=peer.server_address[0], port=peer.server_address[1])
            )
            desc = self.host.describe()
            self.assertEqual(desc["inputs"], ["InA", "InB"])
            self.assertEqual(desc["outputs"], ["Out1", "Out2", "Out3", "Out4"])
            self.assertEqual(
                [r["id"] for r in self.host.read("meters", {})["channels"]], desc["inputs"] + desc["outputs"]
            )
            with self.assertRaises(HostError):
                self.host.write("mute", dict(channel="InC", value="on", settings_version="1"))
            self.host.disconnect()

    def test_full_size_lan_peq_capabilities_follow_the_current_link_bank(self):
        from tests.test_session import set_unlinked_classic_crossovers, set_unlinked_fir_crossovers

        for firmware, initialize, owner, follower in (
            ("FIR408 V0113P", set_unlinked_fir_crossovers, 152, 290),
            ("DSP408 V0104", set_unlinked_classic_crossovers, 154, 294),
        ):
            with self.subTest(firmware=firmware), LoopbackDsp(firmware) as peer:
                initialize(peer.dsp)
                self.connect_peer(peer)
                self.assertIn("InB", self.host.read("capabilities", {})["write_channels"]["--set-peq"])
                peer.dsp.config_overrides.update({owner: pack("<H", 3), follower: bytes(2)})
                targets = self.host.read("capabilities", {})["write_channels"]["--set-peq"]
                self.assertNotIn("InA", targets)
                self.assertNotIn("InB", targets)
                self.assertIn("InC", targets)
                self.host.disconnect()

    def test_compact_capabilities_follow_live_bank_membership_and_dissolution(self):
        from contextlib import ExitStack
        from struct import pack

        from tests.test_link_group_edits import editing_peer

        for firmware, last in (("DSP204 V0104", "Out4"), ("DSP206 V0104P", "Out6")):
            with self.subTest(firmware=firmware), editing_peer(firmware) as peer, ExitStack() as cleanup:
                self.connect_peer(peer)
                cleanup.callback(self.host.disconnect)
                for operation, selection in (("create", "Out2+" + last), ("dissolve", last)):
                    plan = self.host.write("link-edit-preview", dict(value=operation, channel=selection))
                    self.host.write("link-edit-apply", dict(value=plan["plan"], arg1="1"))
                    groups = self.host.read("links-json", {})["outputs"]
                    targets = self.host.read("capabilities", {})["write_channels"]
                    independent = [g["channel"] for g in groups if g["state"] == "independent"]
                    self.assertEqual(last in independent, operation == "dissolve")
                    for name in ("gain", "mute", "delay", "peq", "crossover"):
                        self.assertEqual(targets["--set-" + name], ["InA", "InB", *independent])
                    for name in ("output-compressor", "limiter"):
                        self.assertEqual(targets["--set-" + name], independent)
                    for name in ("route", "matrix-gain"):
                        self.assertEqual(targets["--set-" + name], [g["channel"] for g in groups])

                # An invalid input bank blocks independent-target edits without blocking the other bank.
                peer.dsp.config_overrides[154] = pack("<H", 0)
                targets = self.host.read("capabilities", {})["write_channels"]
                self.assertEqual(targets["--set-gate"], [])
                self.assertEqual(targets["--set-gain"], [g["channel"] for g in groups])

    def connect_peer(self, peer):
        return self.host.connect(
            dict(transport="tcp", address=peer.server_address[0], port=peer.server_address[1])
        )

    def edit(self, read, operation, channel, value, *args, scoped=False):
        snapshot = self.host.read(read, {"channel": channel} if scoped else {})
        body = dict(channel=channel, value=value, settings_version=snapshot["settings_version"])
        body.update({f"arg{i}": str(arg) for i, arg in enumerate(args, 1)})
        return self.host.write(operation, body)

    def test_fractional_json_selectors_never_reach_the_dsp(self):
        from tests.test_compressors import FIR_RECORD
        from tests.test_fir_generator import RECORD

        fixtures = (
            ("FIR408 V0113P", "peq-json", "peq", "InA", 4.9, (1000, 1, 0, "peak", "off")),
            ("FIR408 V0113P", "input-compressors-json", "input-compressor", "InD", -3, (1, 10, 100, 2, 1000, 2.9)),
            ("FIR408 V0113P", "fir-json", "fir-generator", "Out8", "lowpass", ("0x02", 1000, 1000, 512.9)),
            ("DSP408 V0104", "test-tone", "test-tone-sine", None, 2.9, ()),
        )
        for firmware, read, op, channel, value, args in fixtures:
            with self.subTest(op=op), LoopbackDsp(firmware) as peer:
                peer.dsp.config_overrides.update({542: FIR_RECORD, 1352: RECORD})
                self.connect_peer(peer)
                version = self.host.read(read, {"channel": channel} if op == "peq" else {})["settings_version"]
                body = dict(channel=channel, value=value, settings_version=version)
                body.update({f"arg{i}": arg for i, arg in enumerate(args, 1)})
                start = len(peer.dsp.requests)
                try:
                    with self.assertRaisesRegex(HostError, "whole number"):
                        self.host.write(op, body)
                    self.assertEqual(peer.dsp.requests[start:], [])
                finally:
                    self.host.disconnect()

    def test_boolean_delay_and_peq_q_do_not_become_numeric_settings(self):
        with LoopbackDsp("FIR408 V0113P") as peer:
            self.connect_peer(peer)
            for op, read, args in (
                ("delay", "channel-status", {"value": True}),
                ("peq", "peq-json", {"value": 1, "arg1": 1000, "arg2": True, "arg3": 0, "arg4": "peak", "arg5": "off"}),
            ):
                with self.subTest(op=op):
                    version = self.host.read(read, {"channel": "InA"})["settings_version"]
                    start = len(peer.dsp.requests)
                    with self.assertRaisesRegex(HostError, "Expected a number"):
                        self.host.write(op, dict(channel="InA", settings_version=version, **args))
                    self.assertEqual(peer.dsp.requests[start:], [])

    def test_reviewed_lan_scalar_detects_an_external_change_before_writing(self):
        with LoopbackDsp("FIR408 V0113P") as peer:
            self.connect_peer(peer)
            for op, channel, target, address, replacement in (
                ("gain", "Out8", "-3", 1424, b"\xc8\x00"),
                ("mute", "Out8", "off", 1434, b"\x00"),
                ("phase", "InA", "normal", 148, b"\x01\x00"),
                ("delay", "InA", "1", 150, b"\xc0\x00"),
            ):
                with self.subTest(op=op):
                    version = self.host.read("channel-status", {})["settings_version"]
                    body = dict(channel=channel, value=target, settings_version=version)
                    peer.dsp.config_overrides[address] = replacement
                    with self.assertRaisesRegex(DspError, "scalar_changed"):
                        self.host.write(op, body)
                    with self.assertRaises(HostError) as expired:
                        self.host.write(op, body)
                    self.assertEqual(expired.exception.status, 409)
            self.assertFalse(peer.dsp.received_write)
            self.host.disconnect()

    def test_reviewed_test_tone_detects_an_external_change_before_writing(self):
        from tests.test_tone import tone_fixture

        for firmware, block, address in (("DSP408 V0104", 28, 1436), ("DSP204 V0104", 14, 712)):
            with self.subTest(firmware=firmware), LoopbackDsp(firmware) as peer:
                tone_fixture(peer, block, address)
                self.connect_peer(peer)
                for op, value in (("test-tone-sine", "2"), ("test-tone-source", "sine")):
                    peer.dsp.config_overrides[address] = pack("<HH", 0, 17)
                    version = self.host.read("test-tone", {})["settings_version"]
                    peer.dsp.config_overrides[address] = pack("<HH", 3, 30)
                    with self.assertRaisesRegex(DspError, "test_tone_changed"):
                        self.host.write(op, dict(value=value, settings_version=version))
                    self.assertEqual(self.host.session.test_tone.sine_selector, 30)
                    peer.dsp.config_overrides[address] = pack("<HH", 0, 17)
                    with self.assertRaises(HostError) as expired:
                        self.host.write(op, dict(value=value, settings_version=version))
                    self.assertEqual(expired.exception.status, 409)
                    self.assertFalse(any(command == 0x39 for command, _ in peer.dsp.requests))
                self.host.disconnect()

    def test_invalid_json_db_inputs_do_not_send_a_write(self):
        with LoopbackDsp("FIR408 V0113P") as peer:
            peer.dsp.config_overrides[658] = pack("<5H", 15, 49, 499, 0, 220)
            self.connect_peer(peer)
            for key, bad_value in (("value", True), ("value", "nan"), ("arg4", 3.2), ("arg4", "3.00000000000000001"), ("arg4", True)):
                with self.subTest(key=key, value=bad_value):
                    version = self.host.read("limiters-json", {})["settings_version"]
                    body = dict(channel="Out1", value="-3", arg1=15, arg2=10, arg3=100, arg4=2,
                                settings_version=version)
                    body[key] = bad_value
                    with self.assertRaises(HostError):
                        self.host.write("limiter", body)
                    self.assertFalse(peer.dsp.received_write)

    def test_processing_edits_read_back_native_records_with_operation_versions(self):
        from struct import pack
        from tests.test_compressors import FIR_RECORD
        from tests.test_fir_generator import RECORD
        from tests.test_fir_export import window_data
        from tests.test_session import set_unlinked_fir_crossovers

        with LoopbackDsp("FIR408 V0113P") as peer:
            set_unlinked_fir_crossovers(peer.dsp)
            peer.dsp.config_overrides.update(
                {
                    98: pack("<HHBB", 120, 170, 35, 0),
                    1436: b"\xf7\x00",
                    792: pack("<5H", 1, 280, 79, 81, 256),
                    542: FIR_RECORD,
                    658: pack("<5H", 15, 49, 499, 0, 220),
                    24: pack("<4H", 9, 0, 10, 0),
                    1352: RECORD,
                    1342: b"\x00",
                    1324: b"Speaker8",
                }
            )
            self.connect_peer(peer)
            self.assertEqual(self.edit("channel-status", "name", "Out8", "Hall")["readback"]["name"], "Hall")
            self.assertTrue(
                self.edit("peq-json", "peq", "InA", "4", 8000, 1.2, -3.19, "low-shelf", "off", scoped=True)[
                    "ok"
                ]
            )
            self.assertEqual(self.host.read("peq-json", dict(channel="InA"))["bands"][3]["gain_db"], -3.1)
            self.edit("matrix-json", "route", "Out3", "InA+InD")
            self.edit("matrix-json", "matrix-gain", "Out3", "InD", -6.29)
            route = self.host.read("matrix-json", {})["outputs"][2]["inputs"]
            self.assertEqual([r["channel"] for r in route if r["enabled"]], ["InA", "InD"])
            self.assertEqual(route[3]["gain_db"], -6.2)
            almost = "-0.89999999999999999999999999999999999"
            self.edit("matrix-json", "matrix-gain", "Out3", "InD", almost)
            self.assertEqual(self.host.read("matrix-json", {})["outputs"][2]["inputs"][3]["gain_db"], -0.8)
            self.edit("peq-json", "peq", "InA", "4", 8000, 1.2, almost, "low-shelf", "off", scoped=True)
            self.assertEqual(self.host.read("peq-json", {"channel": "InA"})["bands"][3]["gain_db"], -0.8)
            self.edit("channel-status", "gain", "Out8", "-15.950000000000000000001")
            self.assertEqual(self.host.read("channel-status", {})["channels"][-1]["gain_db"], -16.0)
            self.edit("gates-json", "gate", "InA", "-25.5", 101, 400, 50)
            self.edit("input-compressors-json", "input-compressor", "InD", "-6.26", 7, 999, 3000, 12, 1000, 9)
            self.edit("limiters-json", "limiter", "Out1", "6.49999999999999999999999999999999999", 15, 10, 100, 0)
            self.assertEqual(self.host.read("gates-json", {})["inputs"][0]["hold_ms"], 50)
            self.assertEqual(self.host.read("input-compressors-json", {})["inputs"][3]["type"], 9)
            self.assertEqual(self.host.read("limiters-json", {})["outputs"][0]["threshold_db"], 6.0)
            self.edit("limiters-json", "limiter", "Out1", "6.0", 15, 10, 100, "3.0")
            self.assertEqual(self.host.read("limiters-json", {})["outputs"][0]["knee_db"], 3)
            self.edit("fir-mode-json", "fir-mode", "Out8", "fir", scoped=True)
            self.edit("fir-json", "fir-generator", "Out8", "lowpass", "0x02", 1000, 1000, 1024)
            self.assertEqual(self.host.read("fir-mode-json", dict(channel="Out8"))["mode"], "fir")
            self.assertEqual(self.host.read("fir-json", {})["outputs"][7]["window"], "0x02")
            self.assertEqual(
                self.edit("crossovers-json", "crossover", "Out8", "hp", 1000, "bw12")["readback"]["hp"]["mode"],
                "bw12",
            )
            peer.dsp.fir_window_data = window_data(11)
            self.assertEqual(len(self.host.read("fir-backup", dict(channel="Out8"))["coefficients"]), 512)
            self.host.disconnect()

    def test_preset_confirmation_rechecks_the_active_slot_and_original_name(self):
        for op, slot in (("preset-store", "U02"), ("preset-recall", "U02"), ("preset-recall", "F00")):
            for change in ("slot", "name"):
                with self.subTest(op=op, slot=slot, change=change), LoopbackDsp("FIR408 V0113P") as peer:
                    peer.dsp.active_slot = 1
                    peer.dsp.config_overrides[2] = b"Room" + bytes([0x80])
                    peer.dsp.preset_flags[1] = 255
                    peer.dsp.preset_names[1] = b"Stored"
                    self.connect_peer(peer)
                    try:
                        version = self.host.read("presets-json", {})["settings_version"]
                        if change == "slot":
                            peer.dsp.active_slot = 3
                        else:
                            # These two raw names have the same printable rendering.
                            peer.dsp.config_overrides[2] = b"Room" + bytes([0x81])
                        body = dict(value=slot, arg1="New" if op == "preset-store" else "Stored",
                                    arg2="Stored", settings_version=version)
                        peer.dsp.requests.clear()
                        with self.assertRaises(HostError) as changed:
                            self.host.write(op, body)
                        self.assertEqual(changed.exception.status, 409)
                        self.assertFalse(any(command in (0x20, 0x21, 0x26) for command, _ in peer.dsp.requests))
                        self.assertLessEqual(sum(command == 0x29 for command, _ in peer.dsp.requests), 1)
                        newer = self.host.read("presets-json", {})["settings_version"]
                        self.assertNotEqual(version, newer)
                    finally:
                        self.host.disconnect()

    def test_preset_store_stops_before_flash_when_active_preset_changes_after_naming(self):
        from unittest.mock import patch
        from dsp408_controller.protocol import DspError

        for firmware, change in (("DSP408 V0104", "slot"), ("FIR408 V0113P", "name")):
            with self.subTest(firmware=firmware, change=change), LoopbackDsp(firmware) as peer:
                peer.dsp.active_slot = 1
                peer.dsp.config_overrides[2] = b"Live"
                self.connect_peer(peer)
                try:
                    version = self.host.read("presets-json", {})["settings_version"]
                    respond = peer.dsp.respond
                    def change_after_name(request):
                        result = respond(request)
                        if request[3] == 0x26:
                            if change == "slot":
                                peer.dsp.active_slot = 3
                            else:
                                peer.dsp.config_overrides[2] = b"External".ljust(14, b" ")
                        return result
                    body = dict(value="U02", arg1="New", arg2="", settings_version=version)
                    with patch.object(peer.dsp, "respond", side_effect=change_after_name), self.assertRaisesRegex(DspError, "store_unverified"):
                        self.host.write("preset-store", body)
                    self.assertEqual(sum(cmd == 0x26 for cmd, _ in peer.dsp.requests), 1)
                    self.assertFalse(peer.dsp.received_flash_write)
                    with self.assertRaisesRegex(DspError, "reconnect_required"):
                        self.host.read("presets-json", {})
                finally:
                    self.host.disconnect()

    def test_reviewed_store_accepts_a_firmware_that_applies_the_name_at_flash(self):
        from unittest.mock import patch

        with LoopbackDsp("FIR408 V0113P") as peer:
            peer.dsp.config_overrides[2] = b"Live".ljust(14, b" ")
            self.connect_peer(peer)
            version = self.host.read("presets-json", {})["settings_version"]
            respond = peer.dsp.respond
            def delayed_name(request):
                if request[3] == 0x21:
                    peer.dsp.config_overrides[2] = peer.dsp.pending_preset_name
                response = respond(request)
                if request[3] == 0x26:
                    peer.dsp.config_overrides[2] = b"Live".ljust(14, b" ")
                return response
            with patch.object(peer.dsp, "respond", side_effect=delayed_name):
                result = self.host.write("preset-store", dict(value="U02", arg1="Save", arg2="", settings_version=version))
            self.assertEqual(result["outcome"], "verified")
            self.assertEqual(self.host.read("presets-json", {})["active_name"], "Save")

    def test_preset_occupancy_and_explicit_link_resume_after_restart(self):
        from unittest.mock import patch
        from tests.test_link_group_edits import editing_peer
        from dsp408_controller.protocol import DspError

        with editing_peer("DSP408 V0104") as peer:
            self.connect_peer(peer)
            self.edit("presets-json", "preset-store", None, "U02", "Shows", "")
            self.host.read("meters", {})
            self.edit("presets-json", "preset-recall", None, "U02", "Shows")
            self.host.read("meters", {})
            self.host.disconnect()

        with editing_peer("DSP408 V0104") as peer:
            self.connect_peer(peer)
            plan = self.host.write("link-edit-preview", dict(channel="Out2+Out8", value="create"))
            self.assertEqual(plan["members"], ["Out2", "Out8"])
            peer.dsp.drop_link_ack = (5, 130)
            with patch("dsp408_controller.session.LINK_EDIT_ACK_TIMEOUT", 0.1), self.assertRaises(DspError):
                self.host.write("link-edit-apply", dict(value=plan["plan"], arg1="1"))
            self.host.disconnect()
            self.host = BrowserHost(LinkEditStore(Path(self.folder.name)))
            self.addCleanup(self.host.disconnect)
            self.connect_peer(peer)
            saved = self.host.read("link-edit-capabilities", {})["saved_plan"]
            self.assertEqual(saved, plan)
            self.assertNotIn((0x3B, (11, 0)), peer.dsp.requests)
            peer.dsp.drop_link_ack = None
            self.assertTrue(self.host.write("link-edit-apply", dict(value=saved["plan"], arg1="1"))["ok"])
            self.assertEqual(self.host.read("links-json", {})["outputs"][7]["members"], ["Out2", "Out8"])
            self.host.disconnect()

    def test_native_usb_mini_readback_and_fir_checked_edits(self):
        from unittest.mock import patch
        from dsp408_controller.links import HidLink, UsbDevice
        from tests.test_mini_settings import mini_usb
        from tests.test_link_group_edits import emulated_hid
        from tests.test_session import SimulatedDsp, set_unlinked_fir_crossovers

        devices = [
            UsbDevice("/dev/hidraw8", "Other DSP", False),
            UsbDevice("/dev/hidraw9", "Selected DSP", True),
        ]
        with patch("dsp408_controller.browser_host.list_usb_devices", return_value=devices):
            targets = self.host.list_targets("usb")
        self.assertEqual([t["id"] for t in targets], [d.path for d in devices])
        self.assertEqual([t["accessible"] for t in targets], [False, True])
        for firmware in (*MINI_FIRMWARE, "FIR408 V0113P"):
            dsp = mini_usb(firmware).dsp if firmware in MINI_FIRMWARE else SimulatedDsp(firmware)
            if firmware not in MINI_FIRMWARE:
                set_unlinked_fir_crossovers(dsp)
            with (
                emulated_hid(dsp) as link,
                patch.object(HidLink, "open", return_value=link) as open_usb,
                patch.object(HidLink, "__exit__"),
            ):
                self.host.connect(dict(transport="usb", id=targets[1]["id"]))
                open_usb.assert_called_once_with("/dev/hidraw9")
                cap = self.host.read("capabilities", {})["write_channels"]
                if firmware in MINI_FIRMWARE:
                    self.assertEqual(self.host.read("channel-status", {})["channels"][7]["name"], "Speaker4")
                    self.assertEqual(self.host.read("peq-json", dict(channel="Out4"))["bands"][6]["q"], 13.5)
                    self.assertEqual(
                        self.host.read("crossovers-json", {})["outputs"][1]["lp"]["mode"], "unknown"
                    )
                    self.assertEqual(self.host.read("test-tone", {})["source"], "sine")
                    directory = self.host.read("presets-json", {})
                    self.assertEqual(directory["active_slot"], "U30")
                    self.assertEqual(directory["slots"][-1]["name"], "Main Hall")
                    self.assertEqual(cap["--set-mute"], [])
                    self.assertFalse(dsp.received_write)
                else:
                    previous = self.host.read("crossovers-json", {})
                    dsp.config_overrides[1344] = pack("<HHBBBB", 170, 214, 1, 13, 36, 37)
                    updated = self.host.read("crossovers-json", {})
                    self.assertNotEqual(previous["settings_version"], updated["settings_version"])
                    self.assertEqual(updated["outputs"][7]["hp"]["frequency_hz"], 1000)
                    self.assertIs(updated["outputs"][7]["lp"]["writable"], False)
                    self.assertIn("Out8", cap["--set-gain"])
                    self.assertNotIn("--set-name", cap)
                    self.assertIn("presets-json", self.host.describe()["reads"])
                    self.assertEqual(len(self.host.read("presets-json", {})["slots"]), 19)
                    self.assertTrue(self.edit("channel-status", "gain", "Out8", "-3")["ok"])
                self.host.disconnect()

    def test_native_mini_usb_reports_writes_and_uses_reviewed_preset_directory(self):
        from unittest.mock import patch
        from dsp408_controller.links import HidLink
        from tests.test_link_group_edits import emulated_hid
        from tests.test_mini_settings import mini_usb

        dsp = mini_usb(MINI_FIRMWARE[0]).dsp
        with emulated_hid(dsp) as link, patch.object(HidLink, "open", return_value=link), patch.object(HidLink, "__exit__"):
            self.host.connect(dict(transport="usb", id="/dev/hidraw9"))
            self.assertTrue(self.host.read("capabilities", {})["preset_write"])
            self.assertTrue({"preset-store", "preset-recall"}.issubset(self.host.describe()["writes"]))

            before = self.host.read("presets-json", {})
            body = dict(value="U01", arg1="Studio", arg2=before["slots"][0]["name"],
                        settings_version=before["settings_version"])
            self.assertEqual(self.host.write("preset-store", body)["outcome"], "verified")
            self.assertEqual(self.host.read("channel-status", {})["preset_name"], "Studio")
            with self.assertRaises(HostError):
                self.host.write("preset-store", body)
            self.host.read("meters", {})

            after = self.host.read("presets-json", {})
            self.assertEqual((after["active_slot"], after["active_name"]), ("U01", "Studio"))
            self.assertEqual(self.host.write("preset-recall", dict(value="F00", settings_version=after["settings_version"]))[
                "outcome"], "verified")
            self.assertEqual(self.host.read("channel-status", {})["preset_name"], "Default Preset")
            self.host.disconnect()
