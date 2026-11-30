import unittest
from struct import pack
from unittest.mock import patch

from dsp408_controller.equalizer import PeqBand, PeqValues, encode_peq_band
from dsp408_controller.links import TcpLink
from dsp408_controller.protocol import DspError
from dsp408_controller.session import DspSession
from tests.test_session import LoopbackDsp, SimulatedUsb, set_unlinked_classic_crossovers, set_unlinked_fir_crossovers


class PeqTests(unittest.TestCase):
    def test_nominal_q_labels_round_trip_when_copied_to_another_band(self):
        labels = (
            .4, .42, .45, .47, .5, .53, .56, .59, .63, .67, .71, .75, .79, .84, .89, .94, 1, 1.06, 1.12, 1.19, 1.26,
            1.3, 1.4, 1.5, 1.6, 1.7, 1.8, 1.9, 2, 2.1, 2.2, 2.4, 2.5, 2.7, 2.8, 3, 3.2, 3.4, 3.6, 3.8, 4, 4.2, 4.5,
            4.8, 5, 5.3, 5.7, 6, 6.3, 6.7, 7.1, 7.6, 8, 8.5, 9, 9.5, 10.1, 10.7, 11.3, 12, 12.7, 13.5,
            14, 15, 16, 17, 18, 19, 20, 21, 23, 24, 25, 27, 29, 30, 32, 34, 36, 38, 40, 43, 45, 48, 51, 54, 57,
            60, 64, 68, 72, 76, 81, 85, 91, 96, 102, 108, 114, 121, 128,
        )
        for raw, label in enumerate(labels):
            with self.subTest(raw=raw):
                band = PeqBand(120, 170, raw, 0, False)
                self.assertEqual(band.q, label)
                target = PeqValues(1000, 0, band.q, "peak", False)
                other = PeqBand(120, 170, (raw + 1) % 101, 0, False)
                self.assertEqual(encode_peq_band(target, other).q_raw, raw)

    def test_eq_frequency_and_q_follow_c50_editor_thresholds(self):
        before = PeqBand(120, 170, 35, 0, False)
        for hz, q, hz_raw, q_raw in (
            (1011.6194403019225, 1.30, 170, 21),
            (1011.61945, 1.360087734441116, 171, 22),
            (19.686266, 1.360087734436392, 0, 21),
        ):
            actual = encode_peq_band(PeqValues(hz, 0, q, "peak", False), before)
            self.assertEqual((actual.frequency_raw, actual.q_raw), (hz_raw, q_raw))

    def test_typed_peq_gain_selects_signed_tenths_and_readback_round_trips(self):
        before = PeqBand(120, 170, 35, 0, False)
        for entered, raw in ((-11.55, 5), (-3.19, 89), (-0.09, 120), (0.09, 120), (3.19, 151)):
            with self.subTest(entered=entered):
                self.assertEqual(encode_peq_band(PeqValues(1000, entered, 3, "peak", False), before).gain_raw, raw)
        for raw in range(241):
            band = PeqBand(raw, 170, 35, 0, False)
            self.assertEqual(encode_peq_band(PeqValues(1000, band.gain_db, 3, "peak", False), band).gain_raw, raw)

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
            set_unlinked_fir_crossovers(peer.dsp)
            peer.dsp.config_overrides.update({98: pack("<HHBB", 120, 170, 35, 0), 1436: b"\xf7\x00"})
            with TcpLink.open(*peer.server_address) as link:
                session = DspSession(link)
                baseline = session.read_peq(0)[3]
                target = PeqValues(8000, -3.19, 1.2, "low-shelf", False)
                status, band = session.set_peq(0, 3, target, baseline)
                self.assertEqual(status, "verified")
                self.assertEqual((band.gain_db, band.q_raw, band.filter_type, band.bypassed),
                                 (-3.1, 19, "low-shelf", False))
                reads = [(0x27, (block,)) for block in (1, 2, 28, 3, 5, 8, 11)]
                self.assertEqual(peer.dsp.requests[-(len(reads) * 2 + 1):], [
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

    def test_full_size_peq_requires_an_independent_channel_and_unchanged_neighbor_settings(self):
        for firmware, links, mask in (("FIR408 V0113P", (152, 290), 1436), ("DSP408 V0104", (154, 294), 1412)):
            with self.subTest(firmware=firmware), LoopbackDsp(firmware) as peer:
                independent = set_unlinked_fir_crossovers if firmware.startswith("FIR") else set_unlinked_classic_crossovers
                independent(peer.dsp)
                with TcpLink.open(*peer.server_address) as link:
                    session = DspSession(link)
                    before = session.read_peq(0)[0]
                    values = PeqValues(1000, 1, 3, "peak", True)
                    peer.dsp.config_overrides.update({links[0]: pack("<H", 3), links[1]: bytes(2)})
                    with self.assertRaisesRegex(DspError, "peq_linked"):
                        session.set_peq(0, 0, values, before)
                    self.assertFalse(any(cmd == 0x33 for cmd, _ in peer.dsp.requests))
                    independent(peer.dsp)
                    respond = peer.dsp.respond

                    def change_neighbor(request):
                        result = respond(request)
                        if request[3] == 0x33:
                            peer.dsp.config_overrides[mask] = pack("<H", 3)
                        return result

                    with patch.object(peer.dsp, "respond", side_effect=change_neighbor):
                        with self.assertRaisesRegex(DspError, "peq_unverified"):
                            session.set_peq(0, 0, values, before)
                    self.assertEqual(sum(cmd == 0x33 for cmd, _ in peer.dsp.requests), 1)
                    with self.assertRaisesRegex(DspError, "reconnect_required"):
                        session.read_peq(0)

    def test_missing_ack_or_readback_never_replays_peq_write(self):
        for behavior, error in (("no-ack", "write_unacknowledged"), ("no-readback", "readback_failed")):
            with (self.subTest(behavior=behavior),
                  LoopbackDsp("DSP408 V0104", write_result=behavior) as peer,
                  TcpLink.open(*peer.server_address) as link,
                  patch("dsp408_controller.session.REQUEST_TIMEOUT", 0.1)):
                set_unlinked_classic_crossovers(peer.dsp)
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
                set_unlinked_classic_crossovers(peer.dsp)
                session = DspSession(link)
                baseline = session.read_peq(11)[8]
                status, actual = session.set_peq(11, 8, PeqValues(1000, 0, 3, "peak", True), baseline)
                self.assertEqual((status, actual), ("mismatch", baseline))
                self.assertEqual(len(session.read_meters()), 12)


class CompactPeqTests(unittest.TestCase):
    def prepare(self, device, outputs):
        from tests.test_compact_meters import set_unlinked_crossovers
        set_unlinked_crossovers(device, outputs)
        mask = 700 + (outputs - 4) * 100 + 2 * (outputs + 1)
        global_start = 718 if outputs == 4 else 922
        start = 316 + (outputs - 1) * 100
        device.config_overrides.update({
            start + 30: pack("<HHBB", 120, 170, 35, 3),
            start + 48: pack("<HHBB", 122, 180, 36, 8),
            mask: pack("<H", 0x8001),
            global_start: pack("<HH", 0x4002, 0x8000 | (1 << (outputs - 1))),
        })
        return start, mask, global_start

    def test_lan_dense_selector_split_record_and_independent_bypass(self):
        for firmware, outputs in (("DSP204 V0104", 4), ("DSP204 V0104P", 4), ("DSP206 V0104", 6), ("DSP206 V0104P", 6)):
            with self.subTest(firmware=firmware), LoopbackDsp(firmware) as peer:
                start, mask, global_start = self.prepare(peer.dsp, outputs)
                with TcpLink.open(*peer.server_address) as link:
                    session = DspSession(link)
                    last = outputs + 3
                    bands = session.read_peq(last)
                    self.assertEqual(len(bands), 9)
                    self.assertEqual(len(session.read_peq(1)), 8)
                    self.assertEqual((bands[5].q_raw, bands[5].filter_type, bands[5].bypassed, bands[5].global_bypassed),
                                     (35, "lp6", False, True))
                    self.assertEqual(bands[5].q, 3.0)
                    status, actual = session.set_peq(last, 5, PeqValues(1000, -2, 3, "hp6", True), bands[5])
                    self.assertEqual(status, "verified")
                    self.assertTrue(actual.bypassed and actual.global_bypassed)
                    self.assertEqual(peer.dsp.config_overrides[start + 30], pack("<HHBB", 100, 170, 35, 5))
                    self.assertEqual(peer.dsp.config_overrides[mask], pack("<H", 0x8021))
                    self.assertEqual(peer.dsp.config_overrides[global_start], pack("<HH", 0x4002, 0x8000 | (1 << (outputs - 1))))
                    self.assertEqual(peer.dsp.config_overrides[start + 48], pack("<HHBB", 122, 180, 36, 8))
                    for index in (2, 3, 4 + outputs):
                        with self.assertRaisesRegex(DspError, "invalid_channel"):
                            session.read_peq(index)
                    for invalid_band in (-1, 9):
                        with self.assertRaisesRegex(DspError, "invalid_peq_band"):
                            session.set_peq(last, invalid_band, PeqValues(1000, -2, 3, "hp6", False), actual)
                    self.assertEqual([r for r in peer.dsp.requests if r[0] in (0x33, 0x3C)],
                                     [(0x33, (outputs + 1, 5, 100, 0, 170, 0, 35, 5, 1))])

    def test_compact_peq_gain_uses_editor_truncation_on_both_sides_of_zero(self):
        for firmware, outputs in (("DSP204 V0104", 4), ("DSP204 V0104P", 4),
                                  ("DSP206 V0104", 6), ("DSP206 V0104P", 6)):
            with self.subTest(firmware=firmware), LoopbackDsp(firmware) as peer:
                self.prepare(peer.dsp, outputs)
                with TcpLink.open(*peer.server_address) as link:
                    session = DspSession(link)
                    last = outputs + 3
                    band = session.read_peq(last)[5]
                    for gain, expected in ((3.19, 151), (-3.19, 89), (3.2, 152), (-3.2, 88),
                                           (3.1, 151), (-3.1, 89), (12, 240), (-12, 0)):
                        status, band = session.set_peq(last, 5, PeqValues(1000, gain, 3, "lp6", False), band)
                        self.assertEqual((status, band.gain_raw), ("verified", expected))
                        writes = [request for request in peer.dsp.requests if request[0] == 0x33]
                        self.assertEqual(writes[-1][1][2:4], (expected, 0))

    def test_linked_stale_and_post_ack_collateral_are_rejected(self):
        for fault in ("compact-peq-mask", "compact-peq-global", "compact-peq-record", "compact-peq-link"):
            with self.subTest(fault=fault), LoopbackDsp("DSP204 V0104P", write_result=fault) as peer:
                _, _, global_start = self.prepare(peer.dsp, 4)
                with TcpLink.open(*peer.server_address) as link:
                    session = DspSession(link)
                    original = session.read_peq(7)[5]
                    peer.dsp.config_overrides[global_start] = pack("<HH", 0x4002, 0x8000)
                    target = PeqValues(1000, -2, 3, "hp6", True)
                    stale, fresh = session.set_peq(7, 5, target, original)
                    self.assertEqual(stale, "stale")
                    self.assertFalse(fresh.global_bypassed)
                    peer.dsp.config_overrides[394] = pack("<H", 9)
                    peer.dsp.config_overrides[694] = pack("<H", 0)
                    with self.assertRaisesRegex(DspError, "peq_linked"):
                        session.set_peq(7, 5, target, fresh)
                    self.assertFalse(peer.dsp.received_write)
                    peer.dsp.config_overrides[394] = pack("<H", 1)
                    peer.dsp.config_overrides[694] = pack("<H", 8)
                    with self.assertRaisesRegex(DspError, "peq_unverified"):
                        session.set_peq(7, 5, target, fresh)
                    with self.assertRaisesRegex(DspError, "reconnect_required"):
                        session.read_meters()
                    self.assertEqual(sum(command == 0x33 for command, _ in peer.dsp.requests), 1)

    def test_compact_usb_peq_remains_unavailable(self):
        link = SimulatedUsb("DSP204 V0104")
        session = DspSession(link)
        before = len(link.dsp.requests)
        with self.assertRaisesRegex(DspError, "read_only"):
            session.read_peq(4)
        with self.assertRaisesRegex(DspError, "read_only"):
            session.set_peq(4, 0, PeqValues(1000, 0, 1, "peak", False), None)
        self.assertEqual(len(link.dsp.requests), before)
