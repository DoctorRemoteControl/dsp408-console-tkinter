import unittest
from unittest.mock import patch

from dsp408_controller.links import TcpLink
from dsp408_controller.protocol import DspError, required_blocks
from dsp408_controller.session import DspSession
from tests.test_session import LoopbackDsp, SimulatedUsb

FIR = "FIR408 V0113P"


class FirModeTests(unittest.TestCase):
    def test_reads_all_output_modes_without_extra_startup_commands(self):
        addresses = (586, 694, 802, 910, 1018, 1126, 1234, 1342)
        records = dict(zip(addresses, (b"\0", b"\1", b"\0", b"\1", b"\0", b"\1", b"\2", b"\1")))
        expected = (None,) * 4 + ("iir", "fir", "iir", "fir", "iir", "fir", None, "fir")
        with LoopbackDsp(FIR) as peer, TcpLink.open(*peer.server_address) as link:
            peer.dsp.config_overrides.update(records)
            session = DspSession(link)
            self.assertEqual(session.fir_modes, expected)
            self.assertEqual([args[0] for code, args in peer.dsp.requests if code == 0x27], list(range(32)))
        usb = SimulatedUsb(FIR)
        usb.dsp.config_overrides.update(records)
        session = DspSession(usb)
        self.assertEqual(session.fir_modes, expected)
        self.assertEqual([args[0] for code, args in usb.dsp.requests if code == 0x27], list(required_blocks(FIR)))
        with self.assertRaisesRegex(DspError, "read_only"):
            session.set_fir_mode(4, "fir", "iir")
        self.assertFalse(usb.dsp.received_write)

    def test_writes_exact_selected_output_and_verifies_mode(self):
        with LoopbackDsp(FIR) as peer, TcpLink.open(*peer.server_address) as link:
            session = DspSession(link)
            for index, block in enumerate((11, 13, 16, 18, 20, 22, 24, 26), 4):
                with self.subTest(channel=index):
                    start = len(peer.dsp.requests)
                    self.assertEqual(session.set_fir_mode(index, "fir", "iir"), "verified")
                    self.assertEqual(session.fir_modes[index], "fir")
                    read = (0x27, (block,))
                    self.assertEqual(peer.dsp.requests[start:], [read, (0x4C, (index, 1)), read])
                    self.assertEqual(session.set_fir_mode(index, "iir", "fir"), "verified")

    def test_stale_reports_actual_or_unknown_without_writing(self):
        with LoopbackDsp(FIR) as peer, TcpLink.open(*peer.server_address) as link:
            session = DspSession(link)
            for raw, expected in ((b"\1", "fir"), (b"\2", None)):
                peer.dsp.config_overrides[1342] = raw
                self.assertEqual(session.set_fir_mode(11, "fir", "iir"), "stale")
                self.assertEqual(session.fir_modes[11], expected)
            self.assertFalse(peer.dsp.received_write)

    def test_mismatch_reports_the_actual_mode_without_replaying(self):
        with LoopbackDsp(FIR, write_result="mismatch") as peer, TcpLink.open(*peer.server_address) as link:
            session = DspSession(link)
            self.assertEqual(session.set_fir_mode(6, "fir", "iir"), "mismatch")
            self.assertEqual(session.fir_modes[6], "iir")
            self.assertEqual(sum(code == 0x4C for code, _ in peer.dsp.requests), 1)

    def test_preset_recall_reloads_modes_and_waits_for_meters_before_writing(self):
        with LoopbackDsp(FIR) as peer, TcpLink.open(*peer.server_address) as link:
            peer.dsp.preset_flags[0] = 0xFF
            peer.dsp.preset_names[0] = b"Stage"
            peer.dsp.preset_configurations[1] = {1342: bytes((1,))}
            session = DspSession(link)
            self.assertEqual(session.fir_modes[11], "iir")
            slot = session.read_presets().slots[1]
            status, _ = session.recall_preset(slot)
            self.assertEqual(status, "verified")
            self.assertEqual(session.fir_modes[11], "fir")
            with self.assertRaisesRegex(DspError, "preset_waiting_for_meter"):
                session.set_fir_mode(11, "iir", "fir")
            self.assertNotIn((0x4C, (11, 0)), peer.dsp.requests)
            session.read_meters()
            self.assertEqual(session.set_fir_mode(11, "iir", "fir"), "verified")

    def test_unsupported_profile_input_and_invalid_mode_send_no_write(self):
        for firmware, index in (("DSP408 V0104", 4), (FIR, 0)):
            with (self.subTest(firmware=firmware, index=index), LoopbackDsp(firmware) as peer,
                  TcpLink.open(*peer.server_address) as link):
                session = DspSession(link)
                self.assertIsNone(session.fir_modes[index])
                start = len(peer.dsp.requests)
                with self.assertRaisesRegex(DspError, "fir_mode_unavailable"):
                    session.set_fir_mode(index, "fir", "iir")
                self.assertEqual(peer.dsp.requests[start:], [])
        with LoopbackDsp(FIR) as peer, TcpLink.open(*peer.server_address) as link:
            session = DspSession(link)
            with self.assertRaisesRegex(DspError, "invalid_fir_mode"):
                session.set_fir_mode(4, "unsupported", "iir")
            with self.assertRaisesRegex(DspError, "invalid_fir_mode"):
                session.set_fir_mode(4, "fir", None)
            self.assertFalse(peer.dsp.received_write)

    def test_missing_ack_or_readback_requires_reconnect(self):
        for fault, error in (("no-ack", "write_unacknowledged"), ("no-readback", "readback_failed")):
            with (self.subTest(fault=fault), LoopbackDsp(FIR, write_result=fault) as peer,
                  TcpLink.open(*peer.server_address) as link, patch("dsp408_controller.session.REQUEST_TIMEOUT", 0.1)):
                peer.dsp.failed_readback_blocks = (26,)
                session = DspSession(link)
                with self.assertRaisesRegex(DspError, error):
                    session.set_fir_mode(11, "fir", "iir")
                self.assertEqual(sum(code == 0x4C for code, _ in peer.dsp.requests), 1)
                with self.assertRaisesRegex(DspError, "reconnect_required"):
                    session.set_fir_mode(11, "fir", "iir")
