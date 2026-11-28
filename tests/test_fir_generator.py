import unittest
from struct import pack
from unittest.mock import patch

from dsp408_controller.fir_generator import FirGeneratorValues
from dsp408_controller.links import TcpLink
from dsp408_controller.protocol import DspError, frequency_hz, required_blocks
from dsp408_controller.session import DspSession
from tests.test_session import LoopbackDsp, SimulatedUsb

FIR = "FIR408 V0113P"
BLOCKS = (11, 12, 14, 16, 18, 20, 22, 24, 25, 27)
RECORD = pack("<BBHHH", 3, 10, 0, 300, 8)
EDIT = FirGeneratorValues("lowpass", 2, 1000, 1000, 1024)


class FirGeneratorTests(unittest.TestCase):
    def test_reads_all_outputs_on_demand_and_decodes_split_records_over_usb(self):
        usb = SimulatedUsb(FIR)
        usb.dsp.config_overrides.update({596: RECORD, 1244: pack("<BBHHH", 2, 3, 170, 0, 9)})
        session = DspSession(usb)
        self.assertEqual([args[0] for command, args in usb.dsp.requests if command == 0x27], list(required_blocks(FIR)))
        usb.dsp.requests.clear()
        states = session.read_fir_generators()
        self.assertEqual(len(states), 8)
        self.assertEqual(states[0].values, FirGeneratorValues("bandpass", 10, frequency_hz(0), frequency_hz(300), 512))
        self.assertEqual(states[6].values, FirGeneratorValues("highpass", 3, 1000, frequency_hz(0), 544))
        reads = [(0x27, (block,)) for block in BLOCKS]
        self.assertEqual(usb.dsp.requests, reads)
        with self.assertRaisesRegex(DspError, "read_only"):
            session.set_fir_generator(4, EDIT, states[0])
        self.assertEqual(usb.dsp.requests, reads)

    def test_verified_writes_all_eight_bytes_for_out1_out2_out8(self):
        with LoopbackDsp(FIR) as peer, TcpLink.open(*peer.server_address) as link:
            for address in (596, 704, 1352):
                peer.dsp.config_overrides[address] = RECORD
            session = DspSession(link)
            self.assertEqual([args[0] for command, args in peer.dsp.requests if command == 0x27], list(range(32)))
            states = session.read_fir_generators()
            for index, blocks in ((4, (11, 12)), (5, (14,)), (11, (27,))):
                with self.subTest(index=index):
                    start = len(peer.dsp.requests)
                    status, state = session.set_fir_generator(index, EDIT, states[index - 4])
                    self.assertEqual((status, state.values), ("verified", EDIT))
                    expected = pack("<BBHHH", 1, 2, 170, 170, 24)
                    reads = [(0x27, (block,)) for block in blocks]
                    self.assertEqual(peer.dsp.requests[start:], [*reads, (0x4B, (index, *expected)), *reads])

    def test_unedited_frequency_words_preserved_and_bypass_saves_every_field(self):
        with LoopbackDsp(FIR) as peer, TcpLink.open(*peer.server_address) as link:
            initial = pack("<BBHHH", 3, 10, 300, 0, 8)
            peer.dsp.config_overrides[596] = initial
            session = DspSession(link)
            before = session.read_fir_generators()[0]
            target = FirGeneratorValues("bypass", 10, before.values.high_pass_hz, before.values.low_pass_hz, 512)
            status, actual = session.set_fir_generator(4, target, before)
            self.assertEqual((status, actual.record), ("verified", b"\0" + initial[1:]))
            self.assertIn((0x4B, (4, *actual.record)), peer.dsp.requests)

    def test_unknown_fields_external_and_unconfirmed_outputs_are_read_only(self):
        with LoopbackDsp(FIR) as peer, TcpLink.open(*peer.server_address) as link:
            peer.dsp.config_overrides.update({
                596: pack("<BBHHH", 4, 255, 0xffff, 0xffff, 512),
                704: pack("<BBHHH", 0, 11, 301, 170, 25),
                812: pack("<BBHHH", 5, 0, 0, 0, 0),
            })
            session = DspSession(link)
            rows = session.read_fir_generators()
            self.assertEqual(rows[0].values, FirGeneratorValues("external", None, None, None, 512))
            self.assertEqual(rows[1].values, FirGeneratorValues("bypass", None, None, 1000, None))
            self.assertIsNone(rows[2])
            with self.assertRaisesRegex(DspError, "unknown_setting"):
                session.set_fir_generator(4, EDIT, rows[0])
            with self.assertRaisesRegex(DspError, "unknown_setting"):
                session.set_fir_generator(5, EDIT, rows[1])
            with self.assertRaisesRegex(DspError, "fir_generator_read_only"):
                session.set_fir_generator(7, EDIT, rows[3])
            self.assertFalse(peer.dsp.received_write)

    def test_stale_and_mismatch_return_actual_generator(self):
        with LoopbackDsp(FIR, write_result="mismatch") as peer, TcpLink.open(*peer.server_address) as link:
            peer.dsp.config_overrides[596] = RECORD
            session = DspSession(link)
            before = session.read_fir_generators()[0]
            peer.dsp.config_overrides[596] = RECORD[:-2] + pack("<H", 9)
            status, current = session.set_fir_generator(4, EDIT, before)
            self.assertEqual((status, current.values.taps), ("stale", 544))
            self.assertFalse(peer.dsp.received_write)
            self.assertEqual(session.set_fir_generator(4, EDIT, current), ("mismatch", current))
            self.assertEqual(sum(command == 0x4B for command, _ in peer.dsp.requests), 1)

    def test_rejects_invalid_fields_and_unsupported_profile_before_writes(self):
        with LoopbackDsp("DSP408 V0104") as peer, TcpLink.open(*peer.server_address) as link:
            session = DspSession(link)
            with self.assertRaisesRegex(DspError, "fir_generator_unavailable"):
                session.read_fir_generators()
            self.assertFalse(peer.dsp.received_write)
        with LoopbackDsp(FIR) as peer, TcpLink.open(*peer.server_address) as link:
            session = DspSession(link)
            baseline = session.read_fir_generators()[0]
            for values in (FirGeneratorValues("external", 1, 1000, 1000, 512),
                           FirGeneratorValues("bypass", 11, 1000, 1000, 512),
                           FirGeneratorValues("bypass", 1, 19.68, 1000, 512),
                           FirGeneratorValues("bypass", 1, 1000, 20161, 512),
                           FirGeneratorValues("bypass", 1, 1000, 1000, 513)):
                with self.subTest(values=values), self.assertRaisesRegex(DspError, "invalid_fir_generator"):
                    session.set_fir_generator(4, values, baseline)
            self.assertFalse(peer.dsp.received_write)

    def test_missing_ack_or_second_split_block_requires_reconnect(self):
        for fault, error in (("no-ack", "write_unacknowledged"), ("no-readback", "readback_failed")):
            with (self.subTest(fault=fault), LoopbackDsp(FIR, write_result=fault) as peer,
                  TcpLink.open(*peer.server_address) as link, patch("dsp408_controller.session.REQUEST_TIMEOUT", 0.1)):
                peer.dsp.config_overrides[596] = RECORD
                peer.dsp.failed_readback_blocks = (12,)
                session = DspSession(link)
                before = session.read_fir_generators()[0]
                with self.assertRaisesRegex(DspError, error):
                    session.set_fir_generator(4, EDIT, before)
                self.assertEqual(sum(command == 0x4B for command, _ in peer.dsp.requests), 1)
                with self.assertRaisesRegex(DspError, "reconnect_required"):
                    session.read_fir_generators()
