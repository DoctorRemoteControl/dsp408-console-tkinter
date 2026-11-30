import unittest
from struct import pack
from unittest.mock import patch

from dsp408_controller.limiters import LimiterValues
from dsp408_controller.links import TcpLink
from dsp408_controller.protocol import DspError
from dsp408_controller.session import DspSession
from tests.test_session import LoopbackDsp, SimulatedUsb


class LimiterTests(unittest.TestCase):
    def test_usb_reads_only_limiter_blocks_and_preserves_full_words(self):
        for firmware, address, index, record, blocks, ratio in (
            ("DSP408 V0104", 664, 0, pack("<4H", 9, 99, 0x0102, 167),
             (13, 15, 17, 19, 21, 23, 25, 27), None),
            ("FIR408 V0113P", 1198, 5, pack("<5H", 0x010F, 9, 99, 0x0102, 167),
             (13, 15, 17, 19, 21, 23, 24, 26, 28), 0x010F),
        ):
            with self.subTest(firmware=firmware):
                link = SimulatedUsb(firmware)
                link.dsp.config_overrides[address] = record
                session = DspSession(link)
                link.dsp.requests.clear()
                states = session.read_limiters()
                state = states[index]
                self.assertEqual(link.dsp.requests, [(0x27, (block,)) for block in blocks])
                self.assertEqual((state.values.ratio, state.values.knee_db, state.values.threshold_db),
                                 (ratio, 0x0102, -6.5))
                self.assertFalse(state.writable)
                with self.assertRaisesRegex(DspError, "read_only"):
                    session.set_limiter(index + 4, state.values, state)
                self.assertEqual(link.dsp.requests, [(0x27, (block,)) for block in blocks])

    def test_fir_and_classic_writes_use_different_record_shapes_and_confirm_all_words(self):
        for firmware, address, index, before, values, encoded, blocks in (
            ("DSP408 V0104", 664, 4, pack("<4H", 49, 499, 0, 220),
             LimiterValues(-6.26, None, 11, 1000, 1.9), pack("<4H", 10, 999, 1, 168), (13,)),
            ("FIR408 V0113P", 1198, 9, pack("<5H", 15, 49, 499, 0, 220),
             LimiterValues(-6.26, 13, 11, 1000, 3), pack("<5H", 13, 10, 999, 3, 168), (23, 24)),
        ):
            with self.subTest(firmware=firmware), LoopbackDsp(firmware) as peer:
                peer.dsp.config_overrides[address] = before
                with TcpLink.open(*peer.server_address) as link:
                    session = DspSession(link)
                    baseline = session.read_limiters()[index - 4]
                    start = len(peer.dsp.requests)
                    status, actual = session.set_limiter(index, values, baseline)
                    self.assertEqual(status, "verified")
                    self.assertEqual(actual.write_args(), tuple(encoded))
                    self.assertEqual(actual.values.threshold_db, -6.0)
                    reads = [(0x27, (block,)) for block in blocks]
                    self.assertEqual(peer.dsp.requests[start:], [*reads, (0x3F, (index, *encoded)), *reads])

    def test_changed_high_knee_word_stops_write_and_returns_read_only_state(self):
        with LoopbackDsp("FIR408 V0113P") as peer:
            peer.dsp.config_overrides[1198] = pack("<5H", 15, 49, 499, 0, 220)
            with TcpLink.open(*peer.server_address) as link:
                session = DspSession(link)
                before = session.read_limiters()[5]
                peer.dsp.config_overrides[1198] = pack("<5H", 15, 49, 499, 0x0100, 220)
                status, actual = session.set_limiter(9, LimiterValues(-6.5, 15, 10, 100, 0), before)
                self.assertEqual((status, actual.values.knee_db, actual.writable), ("stale", 0x0100, False))
                self.assertFalse(peer.dsp.received_write)
                with self.assertRaisesRegex(DspError, "unknown_setting"):
                    session.set_limiter(9, before.values, actual)

    def test_mismatch_publishes_actual_record_without_replay(self):
        with LoopbackDsp("DSP408 V0104", write_result="mismatch") as peer:
            peer.dsp.config_overrides[664] = pack("<4H", 49, 499, 0, 220)
            with TcpLink.open(*peer.server_address) as link:
                session = DspSession(link)
                before = session.read_limiters()[0]
                status, actual = session.set_limiter(4, LimiterValues(-6.5, None, 10, 100, 0), before)
                self.assertEqual((status, actual), ("mismatch", before))
                self.assertEqual(sum(command == 0x3F for command, _ in peer.dsp.requests), 1)
                self.assertEqual(len(session.read_meters()), 12)

    def test_missing_ack_or_readback_disallows_edits_without_retry(self):
        for fault, error in (("no-ack", "write_unacknowledged"), ("no-readback", "readback_failed")):
            with (self.subTest(fault=fault), LoopbackDsp("FIR408 V0113P", write_result=fault) as peer,
                  TcpLink.open(*peer.server_address) as link, patch("dsp408_controller.session.REQUEST_TIMEOUT", 0.1)):
                peer.dsp.config_overrides[1198] = pack("<5H", 15, 49, 499, 0, 220)
                peer.dsp.failed_readback_blocks = (24,)
                session = DspSession(link)
                before = session.read_limiters()[5]
                with self.assertRaisesRegex(DspError, error):
                    session.set_limiter(9, LimiterValues(-6.5, 15, 10, 100, 0), before)
                self.assertEqual(sum(command == 0x3F for command, _ in peer.dsp.requests), 1)
                with self.assertRaisesRegex(DspError, "reconnect_required"):
                    session.read_limiters()

    def test_invalid_values_or_input_indices_send_no_write(self):
        with LoopbackDsp("FIR408 V0113P") as peer, TcpLink.open(*peer.server_address) as link:
            peer.dsp.config_overrides[658] = pack("<5H", 15, 49, 499, 0, 220)
            session = DspSession(link)
            baseline = session.read_limiters()[0]
            with self.assertRaisesRegex(DspError, "invalid_limiter_output"):
                session.set_limiter(0, baseline.values, baseline)
            for values in (LimiterValues(-100, 15, 10, 100, 0), LimiterValues(-5, None, 10, 100, 0),
                           LimiterValues(-5, 15, 0, 100, 0), LimiterValues(-5, 15, 10, 9, 0),
                           LimiterValues(-5, 15, 10, 100, 1.2)):
                with self.subTest(values=values), self.assertRaisesRegex(DspError, "invalid_limiter"):
                    session.set_limiter(4, values, baseline)
            self.assertFalse(peer.dsp.received_write)
