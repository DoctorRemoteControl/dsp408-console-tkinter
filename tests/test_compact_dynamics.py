import struct
import unittest

from dsp408_controller.compressors import CompressorValues
from dsp408_controller.gates import GateValues
from dsp408_controller.limiters import LimiterValues
from dsp408_controller.links import TcpLink
from dsp408_controller.protocol import DspError
from dsp408_controller.session import DspSession
from tests.test_session import LoopbackDsp, SimulatedUsb, reply


PROFILES = ("DSP204 V0104", "DSP204 V0104P", "DSP206 V0104", "DSP206 V0104P")


def words(*values):
    return struct.pack(f"<{len(values)}H", *values)


def fixture(peer, count):
    dsp = peer.dsp
    for channel in range(2):
        dsp.config_overrides[24 + 140 * channel] = words(1, 99, 19, 80)
        dsp.config_overrides[154 + 140 * channel] = words(1 << channel)
    for channel in range(count):
        dsp.config_overrides[370 + 100 * channel] = words(0, 4, 199, 3, 180)
        dsp.config_overrides[380 + 100 * channel] = words(5, 299, 4, 220)
        dsp.config_overrides[394 + 100 * channel] = words(1 << channel)
    respond = dsp.respond
    corrupt = set()

    def respond_dynamics(request):
        command = request[3]
        if command == 0x40:
            # Both raw outputs' activity bits stay high. Only stored controls change.
            dsp.requests.append((command, ()))
            flags = (1 << count) - 1
            return reply(command, bytes(36) + bytes((flags, flags)))
        if command not in (0x30, 0x3E, 0x3F):
            return respond(request)
        selector, *body = request[4:]
        dsp.requests.append((command, tuple(request[4:])))
        out = selector - 2
        address = {0x30: 370 + 100 * out, 0x3E: 24 + 140 * selector, 0x3F: 380 + 100 * out}[command]
        dsp.config_overrides[address] = bytes(body)
        if "companion" in corrupt:
            dsp.config_overrides[370 + 100 * out] = words(1, 5, 199, 3, 180)
        if "links" in corrupt:
            dsp.config_overrides[154] = words(0x100)
        return reply(1, b"\x05" if "ack" in corrupt else b"")

    dsp.respond = respond_dynamics
    return corrupt


class CompactDynamicsTests(unittest.TestCase):
    def test_physical_records_checked_writes_and_meter_gates(self):
        for profile in PROFILES:
            with self.subTest(profile=profile), LoopbackDsp(profile) as peer:
                outputs = 4 if profile.startswith("DSP204") else 6
                fixture(peer, outputs)
                with TcpLink.open(*peer.server_address) as link:
                    session = DspSession(link)
                    self.assertEqual(len(session.read_gates()), 2)
                    self.assertEqual(len(session.read_compressors()), outputs)
                    self.assertEqual(len(session.read_limiters()), outputs)
                    gate = session.read_gates()[1]
                    comp = session.read_compressors()[-1]
                    limit = session.read_limiters()[-1]
                    index = outputs + 3
                    self.assertFalse(session.read_meters()[-1].panel_limit)
                    status, gate = session.set_gate(1, GateValues(-51.99, 5, 110, 45), gate)
                    self.assertEqual(gate.values.threshold_db, -51.5)
                    self.assertEqual(status, "verified")
                    status, comp = session.set_compressor(index, CompressorValues(4.89, 3, 15, 125, 5, None, None), comp)
                    self.assertEqual(comp.values.threshold_db, 4.5)
                    self.assertEqual(status, "verified")
                    self.assertTrue(session.read_meters()[-1].panel_limit)
                    self.assertEqual(session.set_limiter(index, LimiterValues(-3.5, None, 20, 210, 6), limit)[0], "stale")
                    limit = session.read_limiters()[-1]
                    status, limit = session.set_limiter(index, LimiterValues(-3.89, None, 20, 210, 6), limit)
                    self.assertEqual(limit.values.threshold_db, -3.5)
                    self.assertEqual(status, "verified")
                    self.assertIsNone(limit.values.ratio)
                    comp = session.read_compressors()[-1]
                    status, _ = session.set_compressor(index, CompressorValues(-4.5, 0, 15, 125, 5, None, None), comp)
                    self.assertEqual(status, "verified")
                    self.assertTrue(session.read_meters()[-1].panel_limit)
                    limit = session.read_limiters()[-1]
                    status, _ = session.set_limiter(index, LimiterValues(20, None, 20, 210, 6), limit)
                    self.assertEqual(status, "verified")
                    self.assertFalse(session.read_meters()[-1].panel_limit)
                    with self.assertRaisesRegex(DspError, "invalid_compressor_channel"):
                        session.set_compressor(1, comp.values, comp)
                    with self.assertRaises(DspError):
                        session.set_limiter(index + 1, limit.values, limit)

                sent = [(cmd, args) for cmd, args in peer.dsp.requests if cmd in (0x30, 0x3E, 0x3F)]
                self.assertEqual(sent, [
                    (0x3E, (1, *words(4, 109, 44, 77))),
                    (0x30, (outputs + 1, *words(3, 14, 124, 5, 189))),
                    (0x3F, (outputs + 1, *words(19, 209, 6, 173))),
                    (0x30, (outputs + 1, *words(0, 14, 124, 5, 171))),
                    (0x3F, (outputs + 1, *words(19, 209, 6, 220))),
                ])

    def test_linked_targets_and_unconfirmed_readback(self):
        for fault in ("companion", "links"):
            with self.subTest(fault=fault), LoopbackDsp(PROFILES[0]) as peer:
                corrupt = fixture(peer, 4)
                with TcpLink.open(*peer.server_address) as link:
                    session = DspSession(link)
                    gate = session.read_gates()[1]
                    limit = session.read_limiters()[0]
                    peer.dsp.config_overrides[394] = words(3)
                    peer.dsp.config_overrides[494] = words(0)
                    with self.assertRaisesRegex(DspError, "dynamics_linked"):
                        session.set_limiter(4, limit.values, limit)
                    self.assertFalse(any(cmd in (0x30, 0x3E, 0x3F) for cmd, _ in peer.dsp.requests))
                    peer.dsp.config_overrides[394] = words(1)
                    peer.dsp.config_overrides[494] = words(2)
                    corrupt.add(fault)
                    with self.assertRaisesRegex(DspError, "dynamics_unverified"):
                        if fault == "companion":
                            session.set_limiter(4, LimiterValues(-3.5, None, 20, 210, 6), limit)
                        else:
                            session.set_gate(1, GateValues(-53.5, 65, 110, 45), gate)
                    with self.assertRaisesRegex(DspError, "reconnect_required"):
                        session.read_meters()

    def test_usb_compact_dynamics_remains_outside_capabilities(self):
        link = SimulatedUsb(PROFILES[1])
        session = DspSession(link)
        requests = list(link.dsp.requests)
        for read in (session.read_gates, session.read_compressors, session.read_limiters):
            with self.assertRaisesRegex(DspError, "read_only"):
                read()
        for write, index, values in (
            (session.set_gate, 0, GateValues(-51.5, 5, 110, 45)),
            (session.set_compressor, 4, CompressorValues(-4.5, 3, 15, 125, 5, None, None)),
            (session.set_limiter, 4, LimiterValues(-3.5, None, 20, 210, 6)),
        ):
            with self.assertRaisesRegex(DspError, "read_only"):
                write(index, values, None)
        self.assertEqual(link.dsp.requests, requests)

    def test_malformed_dynamics_ack_requires_reconnect_without_retry(self):
        with LoopbackDsp(PROFILES[0]) as peer:
            fault = fixture(peer, 4)
            fault.add("ack")
            with TcpLink.open(*peer.server_address) as link:
                session = DspSession(link)
                gate = session.read_gates()[0]
                with self.assertRaisesRegex(DspError, "write_unacknowledged"):
                    session.set_gate(0, GateValues(-51.5, 5, 110, 45), gate)
                with self.assertRaisesRegex(DspError, "reconnect_required"):
                    session.read_meters()
            self.assertEqual(sum(cmd == 0x3E for cmd, _ in peer.dsp.requests), 1)


if __name__ == "__main__":
    unittest.main()
