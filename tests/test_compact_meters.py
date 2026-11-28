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
    def test_native_meters_and_read_only_command_set_over_lan_and_usb(self):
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
                        self.assertIsNone(session.active_preset)
                        self.assertTrue(all(setting.gain_db is None for setting in session.settings))
                        before = [(0x10, ()), (0x13, ())]
                        before += [(0x27, (block,)) for block in range(7, 7 + outputs * 2, 2)]
                        before += [(0x40, ())]
                        self.assertEqual(dsp.requests, before)
                        for method, args in (
                            (session.set_gain, (4, -4)), (session.set_mute, (4, True)),
                            (session.set_delay, (0, 12)), (session.recall_preset, (None,)),
                            (session.read_presets, ()), (session.read_limiters, ()),
                        ):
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
