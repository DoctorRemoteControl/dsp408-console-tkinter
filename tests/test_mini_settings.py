"""Read real Mini USB reply shapes with an in-memory synthetic configuration."""

from struct import pack
import unittest

from dsp408_controller.protocol import DspError
from dsp408_controller.session import DspSession
from tests.test_session import SimulatedUsb


def mini_usb(firmware):
    link = SimulatedUsb(firmware)
    link.dsp.preset_flags = bytearray(30)
    link.dsp.preset_flags[29] = 255
    link.dsp.preset_names = {0: b"Default Preset", 29: b"Main\0Hall"}
    link.dsp.active_slot = 30
    link.dsp.config_overrides = {
        2: b"Live Mix  \0zzz", 16: b" In \xff\0xx", 334: b"Speaker4", 34: pack("<HH", 80, 0x100),
        400: pack("<HHH", 280, 0, 72), 408: pack("<HH", 1, 8),
        342: pack("<H", 0xfffa), 196: pack("<HHBB", 170, 301, 10, 11),
        386: pack("<HHBB", 122, 200, 61, 3), 418: pack("<H", 64), 428: pack("<H", 8),
        98: pack("<4H", 5, 9, 2, 180), 392: pack("<BBHHH", 15, 12, 998, 3, 220),
        420: pack("<HH", 3, 2),
    }
    return link


class MiniSettingsTests(unittest.TestCase):
    def test_read_settings_on_demand_for_both_usb_identities(self):
        for firmware in ("4x4MINI V010", "4x4MINIPRO V010"):
            with self.subTest(firmware=firmware):
                link = mini_usb(firmware)
                session = DspSession(link)
                start = len(link.dsp.requests)
                state = session.read_mini_settings()
                self.assertEqual(link.dsp.requests[start:], [(0x27, (n,)) for n in range(10)])
                self.assertEqual(state.names[0], " In ?")
                self.assertEqual(state.names[7], "Speaker4")
                self.assertEqual(state.channels[0].gain_db, -20)
                self.assertTrue(state.channels[0].polarity_inverted)
                self.assertTrue(state.channels[0].muted)
                self.assertIsNone(state.channels[0].delay_ms)
                self.assertEqual(state.channels[7].gain_db, 0)
                self.assertEqual(state.channels[7].delay_ms, 1.5)
                self.assertTrue(state.channels[7].muted)
                self.assertEqual(state.routes[3], (False, True, False, True))
                high, low = state.crossovers[1]
                self.assertEqual((high.frequency_hz, high.mode), (1000, "LR24"))
                self.assertEqual((low.frequency_hz, low.mode, low.frequency_raw, low.mode_raw), (None, None, 301, 11))
                self.assertEqual([len(bands) for bands in state.peq], [7] * 4)
                band = state.peq[3][6]
                self.assertEqual((band.gain_db, band.frequency_hz, band.q, band.filter_type), (0.2, 2000, 13.5, "lp12"))
                self.assertTrue(band.bypassed and band.global_bypassed)
                self.assertFalse(state.peq[3][0].bypassed)
                self.assertEqual(state.gates[3].values.hold_ms, 3)
                self.assertEqual(state.gates[3].values.threshold_db, 0)
                self.assertEqual(state.compressors[3].values.release_ms, 4)
                self.assertEqual(state.compressors[3].ratio, 15)
                self.assertEqual((state.tone.source_raw, state.tone.frequency_hz), (3, 31.5))
                link.dsp.config_overrides[334] = b"New"
                self.assertEqual(session.read_mini_settings().names[7], "New")
                self.assertFalse(link.dsp.received_write)

    def test_link_partition_validated_separately_for_every_bank(self):
        link = mini_usb("4x4MINIPRO V010")
        for i, mask in enumerate((9, 2, 4, 0)):
            link.dsp.config_overrides[38 + 24 * i] = pack("<H", mask)
        for i, mask in enumerate((1, 2, 4, 24)):
            link.dsp.config_overrides[184 + 74 * i] = pack("<H", mask)
        state = DspSession(link).read_mini_settings()
        self.assertEqual(state.links[3].members, (0, 3))
        self.assertEqual(state.links[4:], (None,) * 4)
        self.assertEqual(state.link_words[7], 24)

    def test_presets_distinguish_source_directory_and_occupancy(self):
        link = mini_usb("4x4MINI V010")
        session = DspSession(link)
        directory = session.read_mini_presets()
        self.assertEqual((directory.active.slot, directory.active.name), (30, "Live Mix"))
        self.assertEqual(len(directory.slots), 31)
        self.assertEqual(directory.slots[30].name, "Main Hall")
        self.assertFalse(directory.slots[1].occupied)
        self.assertEqual([args for cmd, args in link.dsp.requests if cmd == 0x29], [(i,) for i in range(30)])
        for cmd in (0x20, 0x21, 0x26, 0x34, 0x39):
            with self.assertRaisesRegex(DspError, "read_only"):
                session._query(cmd)
        self.assertFalse(link.dsp.received_write)
