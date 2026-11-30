import unittest
from struct import pack
from unittest.mock import patch

from dsp408_controller.browser_host import BrowserHost, HostError
from dsp408_controller.equalizer import PeqValues
from dsp408_controller.links import HidLink
from dsp408_controller.protocol import CLASSIC_FIRMWARE, FIR_FIRMWARE, DspError, channel_link_addresses
from dsp408_controller.session import DspSession
from tests.test_link_group_edits import emulated_hid
from tests.test_session import SimulatedDsp, set_classic_link_bank


def independent_dsp(firmware):
    dsp = SimulatedDsp(firmware)
    for index in (0, 4):
        addresses = channel_link_addresses(firmware, index)
        set_classic_link_bank(dsp, addresses, (1 << i for i in range(len(addresses))))
    dsp.config_overrides[24] = pack("<4H", 1, 10, 10, 100)
    if firmware == FIR_FIRMWARE:
        dsp.config_overrides[542] = pack("<6HBB", 2, 10, 99, 0, 180, 10, 0xA5, 2)
        dsp.config_overrides[1198] = pack("<5H", 2, 10, 99, 0, 180)
    else:
        dsp.config_overrides[1174] = pack("<5H", 2, 10, 99, 0, 180)
        dsp.config_overrides[1184] = pack("<4H", 10, 99, 0, 180)
    return dsp


class UsbProcessingTests(unittest.TestCase):
    def test_peq_hid_rejects_unexpected_changes_to_a_neighboring_band_after_ack(self):
        for firmware, previous_band_end in ((FIR_FIRMWARE, 1407), (CLASSIC_FIRMWARE, 1375)):
            dsp = independent_dsp(firmware)
            with self.subTest(firmware=firmware), emulated_hid(dsp) as usb:
                session = DspSession(usb)
                before = session.read_peq(11)[8]
                values = PeqValues(1000, 1, 3, "peak", True)
                respond = dsp.respond

                def corrupt(request):
                    result = respond(request)
                    if request[3] == 0x33:
                        dsp.config_overrides[previous_band_end] = b"\x7f"
                    return result

                with patch.object(dsp, "respond", side_effect=corrupt), self.assertRaisesRegex(DspError, "peq_unverified"):
                    session.set_peq(11, 8, values, before)
                with self.assertRaisesRegex(DspError, "reconnect_required"):
                    session.set_peq(11, 8, values, before)
                self.assertEqual(sum(cmd == 0x33 for cmd, _ in dsp.requests), 1)

    def test_fir_scalar_rejects_an_external_change_and_expires_the_reviewed_revision(self):
        for op, channel, field, target, address, replacement, expected in (
            ("gain", "Out8", "gain_db", "-3", 1424, b"\xc8\x00", -8.0),
            ("mute", "Out8", "muted", "off", 1434, b"\x00", False),
            ("phase", "InA", "phase", "inverted", 148, b"\x01\x00", "inverted"),
            ("delay", "InA", "delay_ms", "1", 150, b"\xc0\x00", 2.0),
        ):
            dsp = independent_dsp(FIR_FIRMWARE)
            host = BrowserHost()
            with (self.subTest(op=op), emulated_hid(dsp) as usb,
                  patch.object(HidLink, "open", return_value=usb), patch.object(HidLink, "__exit__")):
                host.connect({"transport": "usb", "id": "/dev/hidraw-test"})
                version = host.read("channel-status", {})["settings_version"]
                body = dict(channel=channel, value=target, settings_version=version)
                dsp.config_overrides[address] = replacement
                with self.assertRaisesRegex(DspError, "scalar_changed"):
                    host.write(op, body)
                # Even if another controller restores the original setting, this rejected draft has expired.
                del dsp.config_overrides[address]
                with self.assertRaises(HostError) as stale:
                    host.write(op, body)
                self.assertEqual(stale.exception.status, 409)
                self.assertFalse(dsp.received_write)
                dsp.config_overrides[address] = replacement
                fresh = host.read("channel-status", {})
                row = next(r for r in fresh["channels"] if r["id"] == channel)
                self.assertEqual(row[field], expected)
                self.assertNotEqual(fresh["settings_version"], version)
                host.disconnect()

    def test_fir_channel_status_refreshes_the_reviewed_settings(self):
        dsp = independent_dsp(FIR_FIRMWARE)
        host = BrowserHost()
        with emulated_hid(dsp) as usb, patch.object(HidLink, "open", return_value=usb), patch.object(HidLink, "__exit__"):
            host.connect({"transport": "usb", "id": "/dev/hidraw-test"})
            before = host.read("channel-status", {})
            dsp.out8_raw = 200
            current = host.read("channel-status", {})
            self.assertEqual(current["channels"][-1]["gain_db"], -8.0)
            self.assertNotEqual(current["settings_version"], before["settings_version"])
            with self.assertRaises(HostError) as changed:
                host.write("gain", dict(channel="Out8", value="-2", settings_version=before["settings_version"]))
            self.assertEqual(changed.exception.status, 409)
            self.assertFalse(dsp.received_write)
            host.disconnect()

    def test_fir_scalar_readback_detects_neighbor_and_opposite_bank_changes(self):
        for op, channel, target, command, address in (
            ("gain", "Out8", "-3", 0x34, 1426),  # Out8 polarity
            ("mute", "Out8", "off", 0x35, 1432),  # input mute bits
            ("phase", "InA", "inverted", 0x36, 1430),  # opposite bank's last link
            ("delay", "InA", "1", 0x38, 156),  # name byte in the delay block
        ):
            dsp = independent_dsp(FIR_FIRMWARE)
            host = BrowserHost()
            with (self.subTest(op=op), emulated_hid(dsp) as usb,
                  patch.object(HidLink, "open", return_value=usb), patch.object(HidLink, "__exit__")):
                host.connect({"transport": "usb", "id": "/dev/hidraw-test"})
                body = dict(channel=channel, value=target,
                            settings_version=host.read("channel-status", {})["settings_version"])
                respond = dsp.respond
                def corrupt(request):
                    result = respond(request)
                    if request[3] == command:
                        dsp.config_overrides[address] = b"\x01"
                    return result
                with patch.object(dsp, "respond", side_effect=corrupt), self.assertRaisesRegex(DspError, "scalar_unverified"):
                    host.write(op, body)
                with self.assertRaisesRegex(DspError, "reconnect_required"):
                    host.write(op, body)
                self.assertEqual(sum(cmd == command for cmd, _ in dsp.requests), 1)
                host.disconnect()

    def test_invalid_opposite_fir_link_bank_disables_scalar_writes(self):
        dsp = independent_dsp(FIR_FIRMWARE)
        dsp.config_overrides[152] = b"\x00\x00"
        host = BrowserHost()
        with emulated_hid(dsp) as usb, patch.object(HidLink, "open", return_value=usb), patch.object(HidLink, "__exit__"):
            host.connect({"transport": "usb", "id": "/dev/hidraw-test"})
            caps = host.read("capabilities", {})["write_channels"]
            for op in ("gain", "mute", "phase", "delay"):
                self.assertEqual(caps["--set-" + op], [])
            with self.assertRaisesRegex(DspError, "scalar_linked"):
                host.write("gain", dict(channel="Out8", value="-3",
                           settings_version=host.read("channel-status", {})["settings_version"]))
            self.assertFalse(dsp.received_write)
            host.disconnect()

    def test_fir_mode_over_hid_reads_live_mode_and_changes_only_the_selected_output(self):
        dsp = independent_dsp(FIR_FIRMWARE)
        host = BrowserHost()
        with emulated_hid(dsp) as usb, patch.object(HidLink, "open", return_value=usb), patch.object(HidLink, "__exit__"):
            host.connect({"transport": "usb", "id": "/dev/hidraw-test"})
            targets = host.read("capabilities", {})["write_channels"]
            self.assertEqual(targets["--set-fir-mode"], [f"Out{i}" for i in range(1, 9)])
            self.assertNotIn("--set-fir-generator", targets)
            for selector in range(4, 12):
                channel = f"Out{selector - 3}"
                offset = 586 + 108 * (selector - 4)
                dsp.config_overrides[offset] = b"\x01"
                for confirmed, value in (("fir", "iir"), ("iir", "fir")):
                    state = host.read("fir-mode-json", {"channel": channel})
                    self.assertEqual(state["mode"], confirmed)
                    dsp.requests.clear()
                    host.write("fir-mode", dict(channel=channel, value=value, settings_version=state["settings_version"]))
                    command = (0x4C, (selector, int(value == "fir")))
                    self.assertEqual([req for req in dsp.requests if req[0] != 0x27], [command])
                    before, after = dsp.requests[:dsp.requests.index(command)], dsp.requests[dsp.requests.index(command) + 1:]
                    blocks = {offset // 50, *(address // 50 for bank in (0, 4)
                                               for address in channel_link_addresses(FIR_FIRMWARE, bank))}
                    if value == "fir":
                        blocks = set(range(32))
                    self.assertEqual({args[0] for _, args in before}, blocks)
                    self.assertEqual({args[0] for _, args in after}, blocks)
                    self.assertEqual(dsp.config_overrides[offset], bytes([int(value == "fir")]))
            host.disconnect()

    def test_mode_change_rechecks_baseline_and_link_bank_and_never_replays(self):
        dsp = independent_dsp(FIR_FIRMWARE)
        host = BrowserHost()
        with emulated_hid(dsp) as usb, patch.object(HidLink, "open", return_value=usb), patch.object(HidLink, "__exit__"):
            host.connect({"transport": "usb", "id": "/dev/hidraw-test"})
            channel = {"channel": "Out8"}
            version = host.read("fir-mode-json", channel)["settings_version"]
            dsp.config_overrides[1342] = b"\x01"
            with self.assertRaises(HostError) as stale:
                host.write("fir-mode", dict(**channel, value="fir", settings_version=version))
            self.assertEqual(stale.exception.status, 409)
            state = host.read("fir-mode-json", channel)
            self.assertEqual(state["mode"], "fir")
            body = dict(**channel, value="iir", settings_version=state["settings_version"])
            bank = channel_link_addresses(FIR_FIRMWARE, 11)
            set_classic_link_bank(dsp, bank, (1, 2, 4, 8, 16, 32, 192, 0))
            self.assertNotIn("Out8", host.read("capabilities", {})["write_channels"]["--set-fir-mode"])
            with self.assertRaisesRegex(DspError, "fir_mode_linked"):
                host.write("fir-mode", body)
            self.assertFalse(dsp.received_write)
            set_classic_link_bank(dsp, bank, (1, 2, 4, 8, 16, 32, 64, 128))
            respond = dsp.respond
            def change_input_bank(request):
                reply = respond(request)
                if request[3] == 0x4C:
                    set_classic_link_bank(dsp, channel_link_addresses(FIR_FIRMWARE, 0), (3, 0, 4, 8))
                return reply
            with patch.object(dsp, "respond", side_effect=change_input_bank), self.assertRaisesRegex(DspError, "fir_mode_unverified"):
                host.write("fir-mode", body)
            self.assertTrue(host.session._needs_reconnect)
            self.assertEqual([req for req in dsp.requests if req[0] == 0x4C], [(0x4C, (11, 0))])
            host.disconnect()

    def test_usb_fir_activation_includes_input_taps_and_accepts_exactly_4096(self):
        dsp = independent_dsp(FIR_FIRMWARE)
        # InA has 3073 active taps, Out6's external FIR has 1024 saved taps.
        dsp.config_overrides[142] = pack("<HH", 3073, 0)
        dsp.config_overrides[1136] = pack("<BBHHH", 4, 0, 0, 0, 1024)
        host = BrowserHost()
        with emulated_hid(dsp) as usb, patch.object(HidLink, "open", return_value=usb), patch.object(HidLink, "__exit__"):
            host.connect({"transport": "usb", "id": "/dev/hidraw-test"})
            def change(mode):
                state = host.read("fir-mode-json", {"channel": "Out6"})
                return host.write("fir-mode", dict(channel="Out6", value=mode, settings_version=state["settings_version"]))

            with self.assertRaisesRegex(DspError, "fir_mode_budget.*4097"):
                change("fir")
            self.assertFalse(dsp.received_write)
            dsp.config_overrides[142] = pack("<HH", 3072, 0)
            self.assertTrue(change("fir")["ok"])
            dsp.config_overrides[142] = pack("<HH", 3073, 0)
            self.assertTrue(change("iir")["ok"])
            host.disconnect()

    def test_usb_mode_requires_acknowledgement_and_matching_readback(self):
        for fault, error in (("no-ack", "write_unacknowledged"), ("no-readback", "readback_failed"),
                             ("mismatch", "fir_mode_unverified")):
            dsp = independent_dsp(FIR_FIRMWARE)
            dsp.write_result = fault
            dsp.failed_readback_blocks = (26,)
            host = BrowserHost()
            with (self.subTest(fault=fault), emulated_hid(dsp) as usb,
                  patch.object(HidLink, "open", return_value=usb), patch.object(HidLink, "__exit__")):
                host.connect({"transport": "usb", "id": "/dev/hidraw-test"})
                version = host.read("fir-mode-json", {"channel": "Out8"})["settings_version"]
                with self.assertRaisesRegex(DspError, error):
                    host.write("fir-mode", dict(channel="Out8", value="fir", settings_version=version))
                self.assertTrue(host.session._needs_reconnect)
                self.assertEqual([req for req in dsp.requests if req[0] == 0x4C], [(0x4C, (11, 1))])
                host.disconnect()

    def test_usb_fir_budget_uses_owner_settings_for_every_group_member(self):
        dsp = independent_dsp(FIR_FIRMWARE)
        dsp.config_overrides[142] = pack("<HH", 1537, 0)
        dsp.config_overrides[1136] = pack("<BBHHH", 4, 0, 0, 0, 1024)
        inputs = channel_link_addresses(FIR_FIRMWARE, 0)
        set_classic_link_bank(dsp, inputs, (0, 2, 4, 8))
        with emulated_hid(dsp) as usb:
            from dsp408_controller.session import DspSession
            session = DspSession(usb)
            with self.assertRaisesRegex(DspError, "fir_mode_links_unknown"):
                session.set_fir_mode(9, "fir", "iir")
            set_classic_link_bank(dsp, inputs, (3, 0, 4, 8))
            with self.assertRaisesRegex(DspError, "fir_mode_budget.*4098"):
                session.set_fir_mode(9, "fir", "iir")
            self.assertFalse(dsp.received_write)
            dsp.config_overrides[142] = pack("<HH", 1536, 0)
            dsp.config_overrides[280] = pack("<HH", 2048, 0)
            self.assertEqual(session.set_fir_mode(9, "fir", "iir"), "verified")

    def test_crossover_read_reports_the_pass_with_an_unsupported_q(self):
        dsp = independent_dsp(FIR_FIRMWARE)
        dsp.config_overrides[1344] = pack("<HHBBBB", 100, 214, 1, 13, 37, 36)
        host = BrowserHost()
        with emulated_hid(dsp) as usb, patch.object(HidLink, "open", return_value=usb), patch.object(HidLink, "__exit__"):
            host.connect({"transport": "usb", "id": "/dev/hidraw-test"})
            out8 = host.read("crossovers-json", {})["outputs"][7]
            self.assertIs(out8["hp"]["writable"], False)
            self.assertTrue(out8["lp"].get("writable", True))
            host.disconnect()

    def test_host_advertises_and_writes_profile_specific_records_over_hid(self):
        for firmware in (FIR_FIRMWARE, CLASSIC_FIRMWARE):
            fir = firmware == FIR_FIRMWARE
            dsp = independent_dsp(firmware)
            host = BrowserHost()
            with (self.subTest(firmware=firmware), emulated_hid(dsp) as usb,
                  patch.object(HidLink, "open", return_value=usb), patch.object(HidLink, "__exit__")):
                host.connect({"transport": "usb", "id": "/dev/hidraw-test"})
                caps = host.read("capabilities", {})["write_channels"]
                side = "input" if fir else "output"
                compressor = side + "-compressor"
                inputs, outputs = host.describe()["inputs"], host.describe()["outputs"]
                self.assertEqual(caps["--set-peq"], inputs + outputs)
                self.assertEqual(caps["--set-gate"], inputs)
                self.assertEqual(caps["--set-" + compressor], inputs if fir else outputs)
                self.assertEqual(caps["--set-limiter"], outputs)
                records = [
                    ("gates-json", "gate", "InA", ["-30", "20", "101", "51"], 0x3E, 0, pack("<4H", 19, 100, 50, 120)),
                    (compressor + "s-json", compressor, "InD" if fir else "Out6",
                     ["-28", "5", "11", "102", "4"] + (["1000", "3"] if fir else []), 0x30,
                     3 if fir else 9, pack("<5H", 5, 10, 101, 4, 124) + (pack("<HBB", 170, 0xA5, 3) if fir else b"")),
                    ("limiters-json", "limiter", "Out6", ["-15"] + (["7"] if fir else []) + ["16", "140", "6"],
                     0x3F, 9, (pack("<H", 7) if fir else b"") + pack("<4H", 15, 139, 6, 150)),
                ]
                for read, op, channel, args, command, selector, expected in records:
                    snapshot = host.read(read, {})
                    body = {"channel": channel, "value": args[0], "settings_version": snapshot["settings_version"]}
                    body.update({f"arg{i}": value for i, value in enumerate(args[1:], 1)})
                    self.assertTrue(host.write(op, body)["ok"])
                    self.assertIn((command, (selector, *expected)), dsp.requests)
                    bank = "inputs" if channel.startswith("In") else "outputs"
                    row = next(r for r in host.read(read, {})[bank] if r["channel"] == channel)
                    self.assertEqual(row["threshold_db"], float(args[0]))
                peq = host.read("peq-json", {"channel": "Out6"})
                self.assertTrue(host.write("peq", dict(channel="Out6", value="1", arg1="1000", arg2="1.0",
                                     arg3="-3.09", arg4="peak", arg5="on", settings_version=peq["settings_version"]))["ok"])
                self.assertEqual(host.read("peq-json", {"channel": "Out6"})["bands"][0]["gain_db"], -3)
                self.assertNotIn("--set-route", caps)
                if not fir:
                    self.assertEqual(caps["--set-gain"], [])
                host.disconnect()

    def test_usb_rechecks_gate_snapshot_and_link_bank_before_and_after_write(self):
        dsp = independent_dsp(FIR_FIRMWARE)
        host = BrowserHost()
        with emulated_hid(dsp) as usb, patch.object(HidLink, "open", return_value=usb), patch.object(HidLink, "__exit__"):
            host.connect({"transport": "usb", "id": "/dev/hidraw-test"})
            body = dict(channel="InA", value="-30", arg1="20", arg2="101", arg3="51")
            body["settings_version"] = host.read("gates-json", {})["settings_version"]
            dsp.config_overrides[24] = pack("<4H", 2, 10, 10, 100)
            with self.assertRaises(HostError) as stale:
                host.write("gate", body)
            self.assertEqual(stale.exception.status, 409)
            body["settings_version"] = host.read("gates-json", {})["settings_version"]
            links = channel_link_addresses(FIR_FIRMWARE, 0)
            set_classic_link_bank(dsp, links, (3, 0, 4, 8))
            self.assertEqual(host.read("capabilities", {})["write_channels"]["--set-gate"], ["InC", "InD"])
            with self.assertRaisesRegex(DspError, "dynamics_linked"):
                host.write("gate", body)
            self.assertFalse(dsp.received_write)
            set_classic_link_bank(dsp, links, (1, 2, 4, 8))
            respond = dsp.respond
            def change_links(payload):
                response = respond(payload)
                if payload[3] == 0x3E:
                    set_classic_link_bank(dsp, links, (1, 6, 0, 8))
                return response
            with patch.object(dsp, "respond", side_effect=change_links), self.assertRaisesRegex(DspError, "dynamics_unverified"):
                host.write("gate", body)
            self.assertTrue(host.session._needs_reconnect)
            self.assertEqual(sum(cmd == 0x3E for cmd, _ in dsp.requests), 1)
            host.disconnect()

    def test_transport_rejects_unknown_firmware_channels_lengths_and_raw_fields(self):
        gate = pack("<4H", 19, 100, 50, 120)
        comp = pack("<5H", 5, 10, 101, 4, 124)
        fir_comp = comp + pack("<HBB", 170, 0xA5, 3)
        link = HidLink(17)
        with patch.object(link, "_send_report") as send:
            for firmware, op, selector, raw in (
                (FIR_FIRMWARE, 0x4C, 3, b"\x01"),
                (FIR_FIRMWARE, 0x4C, 12, b"\x01"),
                (FIR_FIRMWARE, 0x4C, 4, b"\x02"),
                (FIR_FIRMWARE, 0x4C, 4, b"\x01\x00"),
                (CLASSIC_FIRMWARE, 0x4C, 4, b"\x01"),
                ("FIR408 V0115P", 0x4C, 4, b"\x01"),
                ("FIR408 V0115P", 0x30, 0, fir_comp),
                ("DSP408 V0104P", 0x30, 4, comp),
                (FIR_FIRMWARE, 0x30, 4, fir_comp),
                (FIR_FIRMWARE, 0x30, 0, fir_comp[:-1] + bytes([10])),
                (FIR_FIRMWARE, 0x30, 0, fir_comp[:10] + pack("<HBB", 301, 0xA5, 3)),
                (CLASSIC_FIRMWARE, 0x30, 4, fir_comp),
                (CLASSIC_FIRMWARE, 0x30, 0, comp),
                (FIR_FIRMWARE, 0x3F, 1, comp),
                (FIR_FIRMWARE, 0x3F, 4, pack("<5H", 16, 10, 99, 0, 180)),
                (CLASSIC_FIRMWARE, 0x3F, 12, gate),
                (CLASSIC_FIRMWARE, 0x3F, 4, comp),
                (CLASSIC_FIRMWARE, 0x3E, 4, gate),
                (FIR_FIRMWARE, 0x3E, 2, pack("<4H", 19, 100, 8, 120)),
            ):
                payload = bytes((0, 1, len(raw) + 2, op, selector)) + raw
                with self.subTest(firmware=firmware, payload=payload.hex()), self.assertRaisesRegex(DspError, "unsupported_usb_request"):
                    link.send_channel_edit(payload, 1, firmware=firmware)
            send.assert_not_called()

    def test_lost_ack_incomplete_readback_or_mismatched_record_requires_reconnect(self):
        for fault, expected in (("no-ack", "write_unacknowledged"), ("no-readback", "readback_failed"),
                                ("mismatch", "dynamics_unverified")):
            dsp = independent_dsp(FIR_FIRMWARE)
            dsp.write_result = fault
            dsp.failed_readback_blocks = (24,)  # The Out6 limiter spans blocks 23 and 24.
            host = BrowserHost()
            with (self.subTest(fault=fault), emulated_hid(dsp) as usb,
                  patch.object(HidLink, "open", return_value=usb), patch.object(HidLink, "__exit__")):
                host.connect({"transport": "usb", "id": "/dev/hidraw-test"})
                version = host.read("limiters-json", {})["settings_version"]
                with self.assertRaisesRegex(DspError, expected):
                    host.write("limiter", dict(channel="Out6", value="-18", arg1="7", arg2="16",
                                               arg3="140", arg4="6", settings_version=version))
                self.assertTrue(host.session._needs_reconnect)
                self.assertEqual(sum(cmd == 0x3F for cmd, _ in dsp.requests), 1)
                host.disconnect()
