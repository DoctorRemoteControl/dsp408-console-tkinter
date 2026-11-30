import unittest
from struct import pack
from unittest.mock import patch

from dsp408_controller.compressors import CompressorValues
from dsp408_controller.links import TcpLink
from dsp408_controller.protocol import DspError, frequency_hz
from dsp408_controller.session import DspSession
from tests.test_session import LoopbackDsp, SimulatedUsb

CLASSIC = "DSP408 V0104"
FIR = "FIR408 V0113P"
CLASSIC_RECORD = pack("<5H", 15, 9, 99, 4, 180)
FIR_RECORD = pack("<6HBB", 15, 9, 99, 4, 180, 1, 0xA5, 3)
FIR_EDIT = CompressorValues(-6.26, 7, 999, 3000, 12, 1000, 9)
CLASSIC_EDIT = CompressorValues(-6.26, 7, 999, 3000, 12, None, None)


class CompressorTests(unittest.TestCase):
    def test_usb_reads_only_the_model_specific_blocks_and_rejects_writes(self):
        for firmware, address, index, record, blocks in (
            (CLASSIC, 654, 4, CLASSIC_RECORD, (13, 15, 17, 19, 21, 23, 25, 27)),
            (FIR, 542, 3, FIR_RECORD, (2, 5, 8, 10, 11)),
        ):
            with self.subTest(firmware=firmware):
                link = SimulatedUsb(firmware)
                link.dsp.config_overrides[address] = record
                session = DspSession(link)
                link.dsp.requests.clear()
                rows = session.read_compressors()
                self.assertEqual(len(rows), 4 if firmware == FIR else 8)
                row = rows[index if firmware == FIR else 0]
                self.assertEqual(row.values, CompressorValues(
                    0.0, 15, 10, 100, 4, frequency_hz(1) if firmware == FIR else None, 3 if firmware == FIR else None,
                ))
                with self.assertRaisesRegex(DspError, "read_only"):
                    session.set_compressor(index, row.values, row)
                self.assertEqual(link.dsp.requests, [(0x27, (block,)) for block in blocks])

    def test_complete_profile_specific_write_and_exact_readback(self):
        for firmware, address, index, record, edit, expected, blocks in (
            (CLASSIC, 1382, 11, CLASSIC_RECORD, CLASSIC_EDIT, pack("<5H", 7, 998, 2999, 12, 168), (27,)),
            (FIR, 542, 3, FIR_RECORD, FIR_EDIT, pack("<6HBB", 7, 998, 2999, 12, 168, 170, 0xA5, 9), (10, 11)),
        ):
            with (self.subTest(firmware=firmware), LoopbackDsp(firmware) as peer,
                  TcpLink.open(*peer.server_address) as link):
                peer.dsp.config_overrides[address] = record
                session = DspSession(link)
                before = session.read_compressors()[-1]
                start = len(peer.dsp.requests)
                status, actual = session.set_compressor(index, edit, before)
                self.assertEqual(status, "verified")
                self.assertEqual(actual.write_args(), tuple(expected))
                reads = [(0x27, (block,)) for block in blocks]
                self.assertEqual(peer.dsp.requests[start:], [*reads, (0x30, (index, *expected)), *reads])

    def test_context_only_change_is_stale_and_next_edit_preserves_new_context(self):
        with LoopbackDsp(FIR) as peer, TcpLink.open(*peer.server_address) as link:
            peer.dsp.config_overrides[542] = FIR_RECORD
            session = DspSession(link)
            before = session.read_compressors()[3]
            peer.dsp.config_overrides[542] = FIR_RECORD[:12] + bytes((0xC9, 3))
            status, current = session.set_compressor(3, FIR_EDIT, before)
            self.assertEqual(status, "stale")
            self.assertEqual(current.values, before.values)
            self.assertFalse(peer.dsp.received_write)
            status, actual = session.set_compressor(3, FIR_EDIT, current)
            self.assertEqual((status, actual.context), ("verified", 0xC9))

    def test_unrecognized_ratio_knee_and_type_remain_visible_but_read_only(self):
        with LoopbackDsp(FIR) as peer, TcpLink.open(*peer.server_address) as link:
            peer.dsp.config_overrides[128] = pack("<6HBB", 0x10F, 9, 99, 0x10C, 0, 1, 3, 11)
            peer.dsp.config_overrides[266] = pack("<6HBB", 15, 9, 99, 4, 180, 301, 3, 0)
            session = DspSession(link)
            first, second, *_ = session.read_compressors()
            self.assertIsNone(second)
            self.assertEqual((first.values.ratio, first.values.knee_db, first.values.type_index), (271, 268, 11))
            self.assertFalse(first.writable)
            with self.assertRaisesRegex(DspError, "unknown_setting"):
                session.set_compressor(0, FIR_EDIT, first)
            self.assertFalse(peer.dsp.received_write)

    def test_context_only_mismatch_after_ack_returns_actual_record(self):
        with LoopbackDsp(FIR) as peer, TcpLink.open(*peer.server_address) as link:
            peer.dsp.config_overrides[542] = FIR_RECORD
            session = DspSession(link)
            before = session.read_compressors()[3]
            respond = peer.dsp.respond

            def change_context(request):
                result = respond(request)
                if request[3] == 0x30:
                    record = peer.dsp.config_overrides[542]
                    peer.dsp.config_overrides[542] = record[:12] + bytes((0xB4, record[-1]))
                return result

            with patch.object(peer.dsp, "respond", side_effect=change_context):
                status, actual = session.set_compressor(3, FIR_EDIT, before)
            self.assertEqual((status, actual.context, actual.values.threshold_db), ("mismatch", 0xB4, -6.0))
            self.assertEqual(sum(command == 0x30 for command, _ in peer.dsp.requests), 1)

    def test_invalid_model_channel_and_values_send_no_write(self):
        with LoopbackDsp(FIR) as peer, TcpLink.open(*peer.server_address) as link:
            peer.dsp.config_overrides[128] = FIR_RECORD
            session = DspSession(link)
            baseline = session.read_compressors()[0]
            with self.assertRaisesRegex(DspError, "invalid_compressor_channel"):
                session.set_compressor(4, FIR_EDIT, baseline)
            for values in (CLASSIC_EDIT, CompressorValues(20.1, 0, 1, 10, 0, 1000, 0),
                           CompressorValues(0, 16, 1, 10, 0, 1000, 0),
                           CompressorValues(0, 0, 1, 10, 0.5, 1000, 0),
                           CompressorValues(0, 0, 1, 10, 0, 19.68, 0),
                           CompressorValues(0, 0, 1, 10, 0, 1000, 10)):
                with self.subTest(values=values), self.assertRaisesRegex(DspError, "invalid_compressor"):
                    session.set_compressor(0, values, baseline)
            self.assertFalse(peer.dsp.received_write)

    def test_missing_ack_or_split_readback_requires_reconnect(self):
        for fault, error in (("no-ack", "write_unacknowledged"), ("no-readback", "readback_failed")):
            with (self.subTest(fault=fault), LoopbackDsp(FIR, write_result=fault) as peer,
                  TcpLink.open(*peer.server_address) as link, patch("dsp408_controller.session.REQUEST_TIMEOUT", 0.1)):
                peer.dsp.config_overrides[542] = FIR_RECORD
                peer.dsp.failed_readback_blocks = (11,)
                session = DspSession(link)
                before = session.read_compressors()[3]
                with self.assertRaisesRegex(DspError, error):
                    session.set_compressor(3, FIR_EDIT, before)
                self.assertEqual(sum(command == 0x30 for command, _ in peer.dsp.requests), 1)
                with self.assertRaisesRegex(DspError, "reconnect_required"):
                    session.read_compressors()
