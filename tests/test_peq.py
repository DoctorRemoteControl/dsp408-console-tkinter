import unittest
from struct import pack
from unittest.mock import patch

from dsp408_controller.equalizer import PeqBand, PeqValues, encode_peq_band
from dsp408_controller.links import TcpLink
from dsp408_controller.protocol import DspError
from dsp408_controller.session import DspSession
from tests.test_session import LoopbackDsp, SimulatedUsb


class PeqTests(unittest.TestCase):
    def test_q_display_model_preserves_raw_selectors_at_two_decimal_places(self):
        for selector in range(101):
            with self.subTest(selector=selector):
                band = PeqBand(120, 170, selector, 0, False)
                expected = max(0.4, 128 / 1.0596 ** (100 - selector))
                self.assertAlmostEqual(band.q, expected)
                for q in (band.q, float(f"{band.q:.2f}")):
                    values = PeqValues(band.frequency_hz, 1, q, "peak", False)
                    self.assertEqual(encode_peq_band(values, band).q_raw, selector)

    def test_eq_frequency_and_q_follow_c50_editor_thresholds(self):
        before = PeqBand(120, 170, 35, 0, False)
        for hz, q, hz_raw, q_raw in (
            (1011.6194403019225, 1.30, 170, 21),
            (1011.61945, 1.360087734441116, 171, 22),
            (19.686266, 1.360087734436392, 0, 21),
        ):
            actual = encode_peq_band(PeqValues(hz, 0, q, "peak", False), before)
            self.assertEqual((actual.frequency_raw, actual.q_raw), (hz_raw, q_raw))
        self.assertEqual(encode_peq_band(PeqValues(1000, -11.55, 3, "peak", False), before).gain_raw, 4)

    def test_selected_channel_is_read_on_demand_over_usb(self):
        for firmware, mask, base, blocks in (
            ("DSP408 V0104", 1434, 1328, (26, 27, 28)),
            ("FIR408 V0113P", 1458, 1360, (27, 28, 29)),
        ):
            with self.subTest(firmware=firmware):
                link = SimulatedUsb(firmware)
                link.dsp.config_overrides = {base + 48: pack("<HHBB", 120, 300, 35, 8),
                                             mask: b"\x00\x01"}
                session = DspSession(link)
                link.dsp.requests.clear()
                bands = session.read_peq(11)
                self.assertEqual(len(bands), 9)
                self.assertEqual(link.dsp.requests, [(0x27, (block,)) for block in blocks])
                band = bands[8]
                self.assertEqual((band.gain_db, band.q_raw, band.filter_type, band.bypassed), (0, 35, "allpass2", True))

    def test_lan_edit_checks_current_record_and_then_exact_split_readback(self):
        with LoopbackDsp("FIR408 V0113P") as peer:
            peer.dsp.config_overrides = {98: pack("<HHBB", 120, 170, 35, 0), 1436: b"\xf7\x00"}
            with TcpLink.open(*peer.server_address) as link:
                session = DspSession(link)
                baseline = session.read_peq(0)[3]
                target = PeqValues(8000, -3.14, 1.2, "low-shelf", False)
                status, band = session.set_peq(0, 3, target, baseline)
                self.assertEqual(status, "verified")
                self.assertEqual((band.gain_db, band.q_raw, band.filter_type, band.bypassed),
                                 (-3.1, 19, "low-shelf", False))
                reads = [(0x27, (block,)) for block in (1, 2, 28)]
                self.assertEqual(peer.dsp.requests[-7:], [
                    *reads, (0x33, (0, 3, 89, 0, 4, 1, 19, 1, 0)), *reads,
                ])

    def test_external_bypass_change_makes_saved_band_stale(self):
        with LoopbackDsp("DSP408 V0104") as peer, TcpLink.open(*peer.server_address) as link:
            session = DspSession(link)
            baseline = session.read_peq(11)[8]
            peer.dsp.config_overrides[1434] = b"\x00\x01"
            status, actual = session.set_peq(11, 8, PeqValues(1000, 0, 1, "peak", False), baseline)
            self.assertEqual(status, "stale")
            self.assertTrue(actual.bypassed)
            self.assertFalse(peer.dsp.received_write)

    def test_missing_ack_or_readback_never_replays_peq_write(self):
        for behavior, error in (("no-ack", "write_unacknowledged"), ("no-readback", "readback_failed")):
            with (self.subTest(behavior=behavior),
                  LoopbackDsp("DSP408 V0104", write_result=behavior) as peer,
                  TcpLink.open(*peer.server_address) as link,
                  patch("dsp408_controller.session.REQUEST_TIMEOUT", 0.1)):
                session = DspSession(link)
                baseline = session.read_peq(11)[8]
                with self.assertRaisesRegex(DspError, error):
                    session.set_peq(11, 8, PeqValues(1000, 0, 3, "peak", True), baseline)
                self.assertEqual(peer.dsp.requests.count((0x33, (11, 8, 120, 0, 170, 0, 35, 0, 1))), 1)
                with self.assertRaisesRegex(DspError, "reconnect_required"):
                    session.read_meters()

    def test_usb_peq_edits_are_rejected_before_any_request(self):
        usb = SimulatedUsb("FIR408 V0113P")
        session = DspSession(usb)
        baseline = session.read_peq(0)[0]
        usb.dsp.requests.clear()
        with self.assertRaisesRegex(DspError, "read_only"):
            session.set_peq(0, 0, PeqValues(1000, 0, 1.2, "peak", True), baseline)
        self.assertEqual(usb.dsp.requests, [])

    def test_mismatched_readback_returns_existing_band_and_keeps_session(self):
        with LoopbackDsp("DSP408 V0104", write_result="mismatch") as peer:
            peer.dsp.config_overrides[1376] = pack("<HHBB", 120, 170, 35, 0)
            with TcpLink.open(*peer.server_address) as link:
                session = DspSession(link)
                baseline = session.read_peq(11)[8]
                status, actual = session.set_peq(11, 8, PeqValues(1000, 0, 3, "peak", True), baseline)
                self.assertEqual((status, actual), ("mismatch", baseline))
                self.assertEqual(len(session.read_meters()), 12)
