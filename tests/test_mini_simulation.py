import unittest

from dsp408_controller.mini_simulation import MiniPresetSimulation
from dsp408_controller.protocol import MINI_FIRMWARE


class MiniSimulationTest(unittest.TestCase):
    def test_windows_1252_names_round_trip_in_14_bytes(self):
        for firmware in MINI_FIRMWARE:
            with self.subTest(firmware=firmware):
                sim = MiniPresetSimulation(firmware)
                name = "Bühne € – Über"
                for invalid in (name + "!", "漢", "A\u0080B", "A\0B"):
                    with self.assertRaises(ValueError):
                        sim.store(2, invalid, None)
                    self.assertFalse(sim.directory().slots[2].occupied)
                sim.store(2, name, None)
                stored = sim.directory().slots[2]
                self.assertEqual(stored.name, name)
                self.assertEqual(stored.raw_name.hex(), "42fc686e652080209620dc626572")
                sim.recall(0)
                sim.recall(2)
                self.assertEqual(sim.directory().active.name, name)

    def test_store_recall_and_independent_readback(self):
        for firmware in MINI_FIRMWARE:
            with self.subTest(firmware=firmware):
                sim = MiniPresetSimulation(firmware)
                self.assertEqual(sim.directory().active.name, "Unsaved Live")
                self.assertEqual([s.number for s in sim.directory().slots if s.occupied], [0, 1, 30])
                with self.assertRaises(ValueError):
                    sim.recall(2)
                with self.assertRaises(ValueError):
                    sim.store(0, "Factory", None)
                with self.assertRaises(ValueError):
                    sim.store(30, "Overwrite", None)
                sim.recall(1)
                sim.set_mute(True)
                sim.store(2, "Live copy", None)
                self.assertEqual(sim.directory().active.slot, 2)
                sim.recall(0)
                self.assertFalse(sim.settings().channels[4].muted)
                sim.recall(2)
                self.assertTrue(sim.settings().channels[4].muted)
                self.assertEqual(sim.settings().channels[4].delay_ms, 1)
                self.assertEqual(sim.directory().active.name, "Live copy")
                self.assertEqual(sim.settings().tone.source_raw, 0)
                previous = sim.directory().slots[30]
                sim.store(30, "", previous)
                with self.assertRaises(ValueError):
                    sim.store(30, "stale", previous)
                self.assertTrue(sim.directory().slots[30].occupied)
                sim.recall(30)
                self.assertEqual(sim.directory().active.name, "")
