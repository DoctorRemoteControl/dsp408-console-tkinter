import unittest
from struct import pack
from unittest.mock import patch

from dsp408_controller.gates import GateValues
from dsp408_controller.links import TcpLink
from dsp408_controller.protocol import DspError
from dsp408_controller.session import DspSession
from tests.test_session import LoopbackDsp, SimulatedUsb

PROFILES = (
    ("DSP408 V0104", 140, (0, 3, 6, 8, 9)),
    ("FIR408 V0113P", 138, (0, 3, 6, 8)),
)
UPDATE = GateValues(-65.49, 999, 3000, 999)
ENCODED = pack("<4H", 998, 2999, 998, 50)


class GateTests(unittest.TestCase):
    def test_reads_only_gate_blocks_and_preserves_short_stored_times_over_usb(self):
        for firmware, stride, blocks in PROFILES:
            with self.subTest(firmware=firmware):
                link = SimulatedUsb(firmware)
                for index in range(4):
                    link.dsp.config_overrides[24 + stride * index] = pack("<4H", 100 + index, index, index + 4, index)
                session = DspSession(link)
                link.dsp.requests.clear()
                gates = session.read_gates()
                self.assertEqual(link.dsp.requests, [(0x27, (block,)) for block in blocks])
                self.assertEqual([gate.values for gate in gates], [
                    GateValues(-90 + index / 2, 101 + index, 1 + index, 5 + index) for index in range(4)
                ])
                with self.assertRaisesRegex(DspError, "read_only"):
                    session.set_gate(3, UPDATE, gates[3])
                self.assertEqual(link.dsp.requests, [(0x27, (block,)) for block in blocks])

    def test_complete_ind_record_is_written_and_read_back_with_profile_specific_blocks(self):
        for firmware, stride, blocks in PROFILES:
            with (self.subTest(firmware=firmware), LoopbackDsp(firmware) as peer,
                  TcpLink.open(*peer.server_address) as link):
                peer.dsp.config_overrides[24 + stride * 3] = pack("<4H", 9, 0, 10, 0)
                session = DspSession(link)
                before = session.read_gates()[3]
                start = len(peer.dsp.requests)
                status, actual = session.set_gate(3, UPDATE, before)
                self.assertEqual((status, actual.values), ("verified", GateValues(-65, 999, 3000, 999)))
                reads = [(0x27, (block,)) for block in blocks if block >= 8]
                self.assertEqual(peer.dsp.requests[start:], [*reads, (0x3E, (3, *ENCODED)), *reads])

    def test_changed_high_attack_byte_stops_write_and_returns_actual_record(self):
        with LoopbackDsp("DSP408 V0104") as peer, TcpLink.open(*peer.server_address) as link:
            peer.dsp.config_overrides[444] = pack("<4H", 9, 99, 99, 180)
            session = DspSession(link)
            before = session.read_gates()[3]
            peer.dsp.config_overrides[444] = pack("<4H", 265, 99, 99, 180)
            status, actual = session.set_gate(3, UPDATE, before)
            self.assertEqual((status, actual.values.attack_ms), ("stale", 266))
            self.assertFalse(peer.dsp.received_write)

    def test_invalid_records_and_writes_are_rejected_without_clamping(self):
        with LoopbackDsp("DSP408 V0104") as peer, TcpLink.open(*peer.server_address) as link:
            for index, record in enumerate(((998, 0, 0, 180), (999, 9, 9, 180),
                                            (0, 3000, 9, 180), (0, 9, 999, 181))):
                peer.dsp.config_overrides[24 + 140 * index] = pack("<4H", *record)
            session = DspSession(link)
            before, *invalid = session.read_gates()
            self.assertEqual(before.values, GateValues(0, 999, 1, 1))
            self.assertEqual(invalid, [None, None, None])
            for values in (GateValues(0.1, 10, 100, 10), GateValues(-90.1, 10, 100, 10),
                           GateValues(-30, 1.5, 100, 10), GateValues(-30, 1, 9, 10),
                           GateValues(-30, 1, 10, 9), GateValues(-30, 1, 10, True)):
                with self.subTest(values=values), self.assertRaisesRegex(DspError, "invalid_gate"):
                    session.set_gate(0, values, before)
            with self.assertRaisesRegex(DspError, "invalid_gate_input"):
                session.set_gate(4, UPDATE, before)
            with self.assertRaisesRegex(DspError, "unknown_setting"):
                session.set_gate(2, UPDATE, None)
            self.assertFalse(peer.dsp.received_write)

    def test_gate_mismatch_returns_current_values_and_never_replays(self):
        with (LoopbackDsp("FIR408 V0113P", write_result="mismatch") as peer,
              TcpLink.open(*peer.server_address) as link):
            peer.dsp.config_overrides[24] = pack("<4H", 9, 99, 99, 180)
            session = DspSession(link)
            before = session.read_gates()[0]
            self.assertEqual(session.set_gate(0, UPDATE, before), ("mismatch", before))
            self.assertEqual(sum(code == 0x3E for code, _ in peer.dsp.requests), 1)
            self.assertEqual(len(session.read_meters()), 12)

    def test_gate_requires_ack_and_complete_readback(self):
        for fault, error in (("no-ack", "write_unacknowledged"), ("no-readback", "readback_failed")):
            with (self.subTest(fault=fault), LoopbackDsp("DSP408 V0104", write_result=fault) as peer,
                  TcpLink.open(*peer.server_address) as link, patch("dsp408_controller.session.REQUEST_TIMEOUT", 0.1)):
                peer.dsp.config_overrides[444] = pack("<4H", 9, 99, 99, 180)
                peer.dsp.failed_readback_blocks = (9,)
                session = DspSession(link)
                before = session.read_gates()[3]
                with self.assertRaisesRegex(DspError, error):
                    session.set_gate(3, UPDATE, before)
                self.assertEqual(sum(code == 0x3E for code, _ in peer.dsp.requests), 1)
                with self.assertRaisesRegex(DspError, "reconnect_required"):
                    session.read_gates()
