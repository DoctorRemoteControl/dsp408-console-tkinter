import unittest
from struct import pack
from unittest.mock import patch

from dsp408_controller.browser_host import BrowserHost, HostError
from dsp408_controller.links import HidLink
from dsp408_controller.protocol import CLASSIC_FIRMWARE, FIR_FIRMWARE, DspError, channel_link_addresses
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
                                     arg3="-3", arg4="peak", arg5="on", settings_version=peq["settings_version"]))["ok"])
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
