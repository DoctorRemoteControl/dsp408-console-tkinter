import struct
import unittest

from dsp408_controller.links import TcpLink
from dsp408_controller.protocol import DspError, encode_frame
from dsp408_controller.session import DspSession
from tests.test_session import LoopbackDsp, SimulatedUsb, reply


PROFILES = (
    ("DSP204 V0104", 14, 712),
    ("DSP204 V0104P", 14, 712),
    ("DSP206 V0104", 18, 916),
    ("DSP206 V0104P", 18, 916),
)


def tone_fixture(peer, block, address, initial=(0, 17)):
    dsp = peer.dsp
    dsp.config_overrides[address] = struct.pack("<HH", *initial)
    respond = dsp.respond
    faults = set()

    def respond_tone(payload):
        if payload[3] == 0x39:
            assert payload[:4] == bytes.fromhex("00 01 03 39")
            source, selector = payload[4:]
            dsp.requests.append((0x39, (source, selector)))
            dsp.config_overrides[address] = struct.pack(
                "<HH", source ^ (0x100 if "wrong-source" in faults else 0),
                selector ^ (0x100 if "wrong-selector" in faults else 0),
            )
            if "no-readback" in faults:
                dsp.dropped_replies[(0x27, (block,))] += 1
            if "full-block" in faults:
                peer.reply_overrides[(0x27, (block,))] = encode_frame(reply(0x24, bytes((block,)) + bytes(50)))
            if "no-ack" in faults:
                return None
            return reply(1, bytes(1) if "bad-ack" in faults else b"")
        return respond(payload)

    dsp.respond = respond_tone
    return faults


class TestToneTests(unittest.TestCase):
    def test_four_profiles_read_short_final_block_and_verify_explicit_sine(self):
        for firmware, block, address in PROFILES:
            with self.subTest(firmware=firmware), LoopbackDsp(firmware) as peer:
                tone_fixture(peer, block, address)
                with TcpLink.open(*peer.server_address) as link:
                    session = DspSession(link)
                    observed = session.read_test_tone()
                    self.assertEqual((observed.source_raw, observed.sine_selector, observed.frequency_hz), (0, 17, 1000))
                    self.assertEqual(peer.dsp.requests[-1], (0x27, (block,)))
                    observed = session.set_test_tone(3, 30)
                    self.assertEqual((observed.source_raw, observed.sine_selector, observed.frequency_hz), (3, 30, 20000))
                    self.assertEqual(session.test_tone, observed)
                    self.assertEqual(peer.dsp.requests[-2:], [(0x39, (3, 30)), (0x27, (block,))])
                    observed = session.set_test_tone(3, 2)
                    self.assertEqual(observed.frequency_hz, 31.5)

    def test_source_only_preserves_fresh_selector_and_analog_recovers_corrupt_word(self):
        firmware, block, address = PROFILES[3]
        with LoopbackDsp(firmware) as peer:
            tone_fixture(peer, block, address, (0x102, 17))
            with TcpLink.open(*peer.server_address) as link:
                session = DspSession(link)
                self.assertEqual(session.read_test_tone().source_raw, 0x102)
                peer.dsp.config_overrides[address] = struct.pack("<HH", 3, 29)
                for source in (1, 2, 3, 0):
                    actual = session.set_test_tone(source)
                    self.assertEqual((actual.source_raw, actual.sine_selector), (source, 29))
                    self.assertEqual(peer.dsp.requests[-3:], [(0x27, (block,)), (0x39, (source, 29)), (0x27, (block,))])
                peer.dsp.config_overrides[address] = struct.pack("<HH", 3, 0x100)
                request_count = len(peer.dsp.requests)
                for source in (1, 2, 3):
                    with self.assertRaisesRegex(DspError, "test_tone_selector_unknown"):
                        session.set_test_tone(source)
                    self.assertEqual(session.test_tone.sine_selector, 0x100)
                    self.assertIsNone(session.test_tone.frequency_hz)
                self.assertEqual(peer.dsp.requests[request_count:], [(0x27, (block,))] * 3)
                actual = session.set_test_tone(0)
                self.assertEqual((actual.source_raw, actual.sine_selector), (0, 0))
                self.assertEqual(peer.dsp.requests[-3:], [(0x27, (block,)), (0x39, (0, 0)), (0x27, (block,))])
                peer.dsp.config_overrides[address] = struct.pack("<HH", 0, 0xFFFF)
                self.assertEqual(session.set_test_tone(3, 17).sine_selector, 17)

    def test_invalid_arguments_and_unverified_transports_emit_no_commands(self):
        firmware, block, address = PROFILES[1]
        with LoopbackDsp(firmware) as peer:
            tone_fixture(peer, block, address)
            with TcpLink.open(*peer.server_address) as link:
                session = DspSession(link)
                request_count = len(peer.dsp.requests)
                for args in ((-1,), (4,), (3, -1), (3, 31), (3, 1.5), (2, 17), (False,)):
                    with self.subTest(args=args), self.assertRaisesRegex(DspError, "invalid_test_tone"):
                        session.set_test_tone(*args)
                self.assertEqual(peer.dsp.requests[request_count:], [])
        for unsupported in ("DSP408 V0104", "FIR408 V0113P"):
            with self.subTest(firmware=unsupported), LoopbackDsp(unsupported) as peer, \
                 TcpLink.open(*peer.server_address) as link:
                session = DspSession(link)
                dsp = peer.dsp
                request_count = len(dsp.requests)
                self.assertIsNone(session.test_tone)
                with self.assertRaisesRegex(DspError, "read_only"):
                    session.read_test_tone()
                with self.assertRaisesRegex(DspError, "read_only"):
                    session.set_test_tone(3, 17)
                self.assertEqual(dsp.requests[request_count:], [])
        link = SimulatedUsb(firmware)
        session = DspSession(link)
        request_count = len(link.dsp.requests)
        with self.assertRaisesRegex(DspError, "read_only"):
            session.read_test_tone()
        with self.assertRaisesRegex(DspError, "read_only"):
            session.set_test_tone(3, 17)
        self.assertEqual(link.dsp.requests[request_count:], [])

    def test_uncertain_write_clears_confirmed_state_and_requires_reconnect(self):
        firmware, block, address = PROFILES[0]
        for fault, error in (
            ("bad-ack", "write_unacknowledged"),
            ("no-ack", "write_unacknowledged"),
            ("no-readback", "readback_failed"),
            ("full-block", "readback_failed"),
            ("wrong-source", "test_tone_unverified"),
            ("wrong-selector", "test_tone_unverified"),
        ):
            with self.subTest(fault=fault), LoopbackDsp(firmware) as peer:
                faults = tone_fixture(peer, block, address)
                with TcpLink.open(*peer.server_address) as link:
                    session = DspSession(link)
                    self.assertEqual(session.read_test_tone().sine_selector, 17)
                    faults.add(fault)
                    request_count = len(peer.dsp.requests)
                    with self.assertRaisesRegex(DspError, error):
                        session.set_test_tone(3, 30)
                    self.assertIsNone(session.test_tone)
                    with self.assertRaisesRegex(DspError, "reconnect_required"):
                        session.read_meters()
                    with self.assertRaisesRegex(DspError, "reconnect_required"):
                        session.set_test_tone(0)
                    expected = [(0x39, (3, 30))]
                    if error != "write_unacknowledged":
                        expected.append((0x27, (block,)))
                    self.assertEqual(peer.dsp.requests[request_count:], expected)

    def test_buffered_tail_after_ack_cannot_confirm_a_write(self):
        firmware, block, address = PROFILES[2]
        with LoopbackDsp(firmware) as peer:
            faults = tone_fixture(peer, block, address)
            forged = bytearray(28)
            struct.pack_into("<HH", forged, 16, 3, 17)
            peer.extra_replies[(0x39, (3, 17))] = encode_frame(reply(0x24, bytes((block,)) + forged))
            with TcpLink.open(*peer.server_address) as link:
                session = DspSession(link)
                faults.add("wrong-selector")
                with self.assertRaisesRegex(DspError, "test_tone_unverified"):
                    session.set_test_tone(3, 17)
                self.assertIsNone(session.test_tone)
