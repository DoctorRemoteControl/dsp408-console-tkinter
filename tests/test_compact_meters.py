"""Offline compact classic meter replays with the native slot and flag order."""

import unittest
from contextlib import nullcontext
from struct import pack

from dsp408_controller.links import TcpLink
from dsp408_controller.protocol import DspError, decode_meters
from dsp408_controller.session import DspSession
from tests.test_session import LoopbackDsp, SimulatedUsb, reply


FIRMWARES = (
    ("DSP204 V0104", 4), ("DSP204 V0104P", 4),
    ("DSP206 V0104", 6), ("DSP206 V0104P", 6),
)


class CompactMeterTests(unittest.TestCase):
    def test_native_meters_and_scoped_startup_over_lan_and_usb(self):
        for firmware, outputs in FIRMWARES:
            for usb in (False, True):
                with self.subTest(firmware=firmware, usb=usb), LoopbackDsp(firmware) as peer:
                    transport = nullcontext(SimulatedUsb(firmware)) if usb else TcpLink.open(*peer.server_address)
                    with transport as link:
                        dsp = link.dsp if usb else peer.dsp
                        dsp.config_overrides = {
                            370: pack("<H", 0x0100), 486: pack("<H", 220), 586: pack("<H", 0x01DC),
                            686: pack("<H", 220), 886: pack("<H", 219),
                        }
                        dsp.config_overrides[142] = pack("<HHBB", 170, 215, 10, 20)
                        dsp.config_overrides[310 + 100 * (outputs - 1)] = pack("<HHBB", 210, 238, 3, 15)
                        dsp.meter_overrides = {
                            0: bytes.fromhex("35 3f 3a 35 3f 3b 35 3f 3c 35 3f 3c"),
                            12: bytes.fromhex("b4 3f cf b4 3f ce b4 3f cd c0 7f 01 00 00 00 b4 3f cf"),
                            36: bytes((0x29, 0xAE)),
                        }
                        session = DspSession(link)
                        self.assertEqual(session.firmware, firmware)
                        self.assertTrue(session.meter_only)
                        meters = session.read_meters()
                        self.assertEqual(len(meters), 2 + outputs)
                        self.assertEqual([m.clip for m in meters], [False, None, True, None, False, None]
                                         + ([False, True] if outputs == 6 else []))
                        self.assertAlmostEqual(meters[0].level_db, -3.000362249, places=7)
                        self.assertAlmostEqual(meters[2].level_db, 3.000181976, places=7)
                        self.assertIsNone(meters[5].level_db)
                        if outputs == 6:
                            self.assertEqual(meters[6].level_db, -140)
                        self.assertEqual([m.compressor for m in meters], [None, None, True, False, False, True]
                                         + ([False, True] if outputs == 6 else []))
                        self.assertEqual([m.limiter for m in meters], [None, None, False, True, True, True]
                                         + ([False, True] if outputs == 6 else []))
                        self.assertEqual([m.panel_limit for m in meters], [None, None, True, False, True, False]
                                         + ([False, True] if outputs == 6 else []))
                        filters = session.crossovers
                        indexes = (0, 1, *range(4, 4 + outputs))
                        self.assertEqual(tuple(index for index, pair in enumerate(filters) if pair), indexes)
                        self.assertEqual([(value.frequency_raw, value.mode, value.q_raw) for value in filters[0]],
                                         [(170, 10, None), (215, 20, None)])
                        self.assertEqual([(value.frequency_raw, value.mode) for value in filters[3 + outputs]],
                                         [(210, 3), (238, 15)])
                        self.assertIsNone(session.active_preset)
                        self.assertEqual(session.settings[0].gain_db, None if usb else -60)
                        before = [(0x10, ()), (0x13, ())]
                        before += [(0x27, (block,)) for block in range(7, 7 + outputs * 2, 2)]
                        before += [(0x27, (block,)) for block in (2, 5, *range(6, 6 + outputs * 2, 2))]
                        if not usb:
                            before += [(0x27, (3,))]
                        before += [(0x40, ())]
                        self.assertEqual(dsp.requests, before)
                        if usb:
                            blocked = [(session.set_gain, (4, -4)), (session.set_mute, (4, True)),
                                       (session.set_delay, (0, 12)), (session.read_limiters, ())]
                        else:
                            blocked = [(session.recall_preset, (None,)), (session.read_presets, ())]
                        for method, args in blocked:
                            with self.subTest(method=method.__name__), self.assertRaisesRegex(DspError, "read_only"):
                                method(*args)
                        self.assertEqual(dsp.requests, before)

    def test_wire_shape_and_missing_gate_data(self):
        firmware = "DSP206 V0104P"
        body = bytearray(38)
        body[36:38] = bytes((0b0011, 0b0001))
        with self.assertRaisesRegex(DspError, "invalid_meter"):
            decode_meters(firmware, reply(0x40, body[:-1]))
        block = bytearray(50)
        block[36:38] = pack("<H", 219)
        out1, out2, out3 = decode_meters(firmware, reply(0x40, body), {7: block})[2:5]
        self.assertTrue(out1.panel_limit)
        self.assertIsNone(out2.panel_limit)
        self.assertFalse(out3.panel_limit)

    def test_rejects_unverified_firmware_names_before_meter_or_settings_reads(self):
        for firmware in ("DSP204 V0104PX", "DSP206 V0105", "DSP204V0104"):
            with self.subTest(firmware=firmware):
                link = SimulatedUsb(firmware)
                with self.assertRaisesRegex(DspError, "unsupported_firmware"):
                    DspSession(link)
                self.assertEqual(link.dsp.requests, [(0x10, ()), (0x13, ())])


def set_unlinked_crossovers(dsp, outputs):
    for offset, count, stride in ((154, 2, 140), (394, outputs, 100)):
        for index in range(count):
            dsp.config_overrides[offset + index * stride] = pack("<H", 1 << index)


class CompactCrossoverTests(unittest.TestCase):
    def test_lan_writes_use_dense_selectors_and_preserve_opposite_pass(self):
        for firmware, outputs in FIRMWARES:
            with self.subTest(firmware=firmware), LoopbackDsp(firmware) as peer:
                set_unlinked_crossovers(peer.dsp, outputs)
                last = 3 + outputs
                peer.dsp.config_overrides[310 + 100 * (outputs - 1)] = pack("<HHBB", 112, 215, 3, 20)
                with TcpLink.open(*peer.server_address) as link:
                    session = DspSession(link)
                    before = session.crossovers[last]
                    self.assertTrue(session.set_crossover(last, 0, 1000, 10, before))
                    self.assertEqual(session.crossovers[last][1], before[1])
                    self.assertEqual(session.crossovers[last][0].frequency_raw, 170)
                    self.assertTrue(session.set_crossover(4, 1, 1000, 5, session.crossovers[4]))
                    expected = [(0x32, (outputs + 1, 170, 0, 10)), (0x31, (2, 170, 0, 5))]
                    self.assertEqual([request for request in peer.dsp.requests if request[0] in (0x31, 0x32)], expected)
                    for index in (2, 3, 4 + outputs):
                        with self.assertRaisesRegex(DspError, "invalid_channel"):
                            session.set_crossover(index, 0, 1000, 10, before)
                    self.assertEqual([request for request in peer.dsp.requests if request[0] in (0x31, 0x32)], expected)

    def test_stale_linked_and_ambiguous_records_are_blocked_before_writing(self):
        with LoopbackDsp("DSP206 V0104P") as peer:
            set_unlinked_crossovers(peer.dsp, 6)
            with TcpLink.open(*peer.server_address) as link:
                session = DspSession(link)
                stale = session.crossovers[4]
                peer.dsp.config_overrides[310] = pack("<HHBB", 0, 171, 0, 10)
                with self.assertRaisesRegex(DspError, "crossover_changed"):
                    session.set_crossover(4, 0, 1000, 10, stale)
                peer.dsp.config_overrides[394] = pack("<H", 0b101)
                peer.dsp.config_overrides[594] = pack("<H", 0)
                for index in (4, 6):
                    with self.assertRaisesRegex(DspError, "crossover_linked"):
                        session.set_crossover(index, 0, 1000, 10, session.crossovers[index])
                self.assertFalse(peer.dsp.received_write)
                self.assertTrue(session.set_crossover(5, 0, 1000, 10, session.crossovers[5]))
                peer.dsp.config_overrides[694] = pack("<H", 0x0108)
                with self.assertRaisesRegex(DspError, "crossover_linked"):
                    session.set_crossover(5, 0, 1000, 10, session.crossovers[5])
                self.assertEqual([request for request in peer.dsp.requests if request[0] in (0x31, 0x32)],
                                 [(0x32, (3, 170, 0, 10))])

    def test_unverified_pair_forces_reconnect_and_does_not_retry(self):
        with LoopbackDsp("DSP204 V0104", write_result="mismatch") as peer:
            set_unlinked_crossovers(peer.dsp, 4)
            with TcpLink.open(*peer.server_address) as link:
                session = DspSession(link)
                with self.assertRaisesRegex(DspError, "crossover_unverified"):
                    session.set_crossover(4, 0, 1000, 10, session.crossovers[4])
                with self.assertRaisesRegex(DspError, "reconnect_required"):
                    session.set_crossover(4, 0, 1000, 10, session.crossovers[4])
                self.assertEqual([request for request in peer.dsp.requests if request[0] in (0x31, 0x32)],
                                 [(0x32, (2, 170, 0, 10))])

    def test_usb_never_sends_a_crossover_write(self):
        for firmware, _ in FIRMWARES:
            with self.subTest(firmware=firmware):
                link = SimulatedUsb(firmware)
                session = DspSession(link)
                with self.assertRaisesRegex(DspError, "read_only"):
                    session.set_crossover(4, 0, 1000, 10, session.crossovers[4])
                self.assertFalse(link.dsp.received_write)


class CompactScalarTests(unittest.TestCase):
    def test_lan_scalars_on_physical_channels_and_no_extra_settings(self):
        for firmware, outputs in FIRMWARES:
            with self.subTest(firmware=firmware), LoopbackDsp(firmware) as peer:
                set_unlinked_crossovers(peer.dsp, outputs)
                final = 388 + 100 * (outputs - 1)
                mute = 698 if outputs == 4 else 898
                peer.dsp.config_overrides.update({
                    148: pack("<3H", 280, 1, 96), final: pack("<3H", 280, 1, 192),
                    mute - 2: pack("<H", 0x4002), mute: pack("<H", 0x8002),
                })
                with TcpLink.open(*peer.server_address) as link:
                    session = DspSession(link)
                    last = 3 + outputs
                    self.assertEqual(session.settings[last].gain_db, 0)
                    self.assertEqual(session.settings[last].delay_ms, 2)
                    self.assertIsNone(session.settings[last].polarity_inverted)
                    self.assertTrue(session.settings[1].muted)
                    self.assertIsNone(session.settings[2].gain_db)
                    self.assertTrue(session.set_gain(last, -6))
                    self.assertTrue(session.set_delay(0, 1.01))
                    self.assertTrue(session.set_mute(last, True))
                    self.assertEqual(peer.dsp.config_overrides[final], pack("<3H", 220, 1, 192))
                    self.assertEqual(peer.dsp.config_overrides[148], pack("<3H", 280, 1, 96))
                    self.assertEqual(peer.dsp.config_overrides[mute], pack("<H", 0x8002 | (1 << (outputs - 1))))
                    self.assertIsNone(session.active_preset)
                    for index in (2, 3, 4 + outputs):
                        with self.assertRaisesRegex(DspError, "invalid_channel"):
                            session.set_gain(index, -6)
                    for operation in (lambda: session.set_polarity(last, True), session.read_presets):
                        with self.assertRaisesRegex(DspError, "read_only"):
                            operation()
                    self.assertEqual([r for r in peer.dsp.requests if r[0] in (0x34, 0x35, 0x38)],
                                     [(0x34, (outputs + 1, 220, 0)), (0x38, (0, 96, 0)),
                                      (0x35, (outputs + 1, 1))])

    def test_rejects_stale_and_linked_without_sending_a_scalar_write(self):
        with LoopbackDsp("DSP206 V0104") as peer:
            set_unlinked_crossovers(peer.dsp, 6)
            peer.dsp.config_overrides[388] = pack("<3H", 280, 0, 96)
            with TcpLink.open(*peer.server_address) as link:
                session = DspSession(link)
                peer.dsp.config_overrides[388] = pack("<3H", 280, 0, 192)
                with self.assertRaisesRegex(DspError, "scalar_changed"):
                    session.set_gain(4, -3)
                self.assertEqual(session.settings[4].delay_ms, 2)
                peer.dsp.config_overrides[394] = pack("<H", 3)
                peer.dsp.config_overrides[494] = pack("<H", 0)
                with self.assertRaisesRegex(DspError, "scalar_linked"):
                    session.set_gain(4, -3)
                with self.assertRaisesRegex(DspError, "scalar_linked"):
                    session.set_mute(5, True)
                self.assertFalse(peer.dsp.received_write)

    def test_reviewed_value_survives_intervening_scalar_readback(self):
        with LoopbackDsp("DSP206 V0104") as peer:
            set_unlinked_crossovers(peer.dsp, 6)
            peer.dsp.config_overrides[388] = pack("<3H", 280, 0, 96)
            with TcpLink.open(*peer.server_address) as link:
                session = DspSession(link)
                reviewed = session.settings[4]
                self.assertTrue(session.set_gain(4, -6))
                with self.assertRaisesRegex(DspError, "scalar_changed"):
                    session.set_gain(4, -3, reviewed=reviewed)
                self.assertEqual([r for r in peer.dsp.requests if r[0] == 0x34], [(0x34, (2, 220, 0))])

    def test_corrupt_full_mute_word_requires_reconnection(self):
        with LoopbackDsp("DSP204 V0104", write_result="compact-mute-mismatch") as peer:
            set_unlinked_crossovers(peer.dsp, 4)
            peer.dsp.config_overrides[698] = pack("<H", 0x8000)
            with TcpLink.open(*peer.server_address) as link:
                session = DspSession(link)
                with self.assertRaisesRegex(DspError, "scalar_unverified"):
                    session.set_mute(4, True)
                with self.assertRaisesRegex(DspError, "reconnect_required"):
                    session.set_gain(4, 0)
                self.assertEqual([r for r in peer.dsp.requests if r[0] in (0x34, 0x35)], [(0x35, (2, 1))])
