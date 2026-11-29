import unittest
from contextlib import contextmanager
from struct import pack

from dsp408_controller.links import TcpLink
from dsp408_controller.session import DspSession
from tests.test_session import LoopbackDsp, SimulatedUsb

FIRMWARE = "DSP408 V0104P"


def populate_v0104p_configuration(dsp):
    # Synthetic distinct records at the classic firmware's configuration offsets.
    for index, address in enumerate((142, 282, 422, 562, 594, 698, 802, 906, 1010, 1114, 1218, 1322)):
        dsp.config_overrides[address] = pack("<HHBB", 100 + index, 200 + index, 1 + index, 10 + index % 11)
    for index, address in enumerate((24, 164, 304, 444)):
        dsp.config_overrides[address] = pack("<4H", 1 + index, 99 + index, 199 + index, 40 + index)
    for slot, address in enumerate((654, 758, 862, 966, 1070, 1174, 1278, 1382)):
        dsp.config_overrides[address] = pack("<5H", 1 + slot, 9 + slot, 49 + slot, slot, 120 + slot)
    for slot, address in enumerate((664, 768, 872, 976, 1080, 1184, 1288, 1392)):
        dsp.config_overrides[address] = pack("<4H", 19 + slot, 99 + slot, 2 + slot, 140 + slot)


@contextmanager
def readback_transport(usb):
    if usb:
        link = SimulatedUsb(FIRMWARE)
        yield link, link.dsp
    else:
        with LoopbackDsp(FIRMWARE) as peer, TcpLink.open(*peer.server_address) as link:
            yield link, peer.dsp


class V0104PReadbackTests(unittest.TestCase):
    def test_crossovers_cover_each_physical_input_and_output(self):
        for usb in (False, True):
            with self.subTest(usb=usb), readback_transport(usb) as (link, dsp):
                populate_v0104p_configuration(dsp)
                session = DspSession(link)
                self.assertEqual(session.firmware, FIRMWARE)
                self.assertEqual(len(session.crossovers), 12)
                for index, pair in enumerate(session.crossovers):
                    with self.subTest(channel=index):
                        self.assertIsNotNone(pair)
                        self.assertEqual(
                            tuple((item.frequency_raw, item.mode, item.q_raw) for item in pair),
                            ((100 + index, 1 + index, None), (200 + index, 10 + index % 11, None)),
                        )
                self.assertTrue(all(setting.gain_db is None for setting in session.settings))

    def test_dynamics_values_keep_physical_order_and_classic_conversions(self):
        for usb in (False, True):
            with self.subTest(usb=usb), readback_transport(usb) as (link, dsp):
                populate_v0104p_configuration(dsp)
                session = DspSession(link)
                gates = session.read_gates()
                compressors = session.read_compressors()
                limiters = session.read_limiters()
                self.assertEqual((len(gates), len(compressors), len(limiters)), (4, 8, 8))
                for index, gate in enumerate(gates):
                    self.assertEqual(vars(gate.values), {
                        "threshold_db": -70 + index / 2, "attack_ms": 2 + index,
                        "release_ms": 100 + index, "hold_ms": 200 + index,
                    })
                for slot, compressor in enumerate(compressors):
                    self.assertEqual(vars(compressor.values), {
                        "threshold_db": -30 + slot / 2, "ratio": 1 + slot, "attack_ms": 10 + slot,
                        "release_ms": 50 + slot, "knee_db": slot, "frequency_hz": None, "type_index": None,
                    })
                for slot, limiter in enumerate(limiters):
                    self.assertEqual(vars(limiter.values), {
                        "threshold_db": -20 + slot / 2, "ratio": None, "attack_ms": 20 + slot,
                        "release_ms": 100 + slot, "knee_db": 2 + slot,
                    })
                self.assertEqual({command for command, _ in dsp.requests}, {0x10, 0x13, 0x27})

    def test_limiter_refresh_updates_panel_without_a_write(self):
        for usb in (False, True):
            with self.subTest(usb=usb), readback_transport(usb) as (link, dsp):
                populate_v0104p_configuration(dsp)
                dsp.config_overrides[1392] = pack("<4H", 49, 499, 0, 220)
                dsp.meter_overrides[37] = b"\x80"
                session = DspSession(link)
                self.assertFalse(session.read_meters()[11].panel_limit)
                dsp.config_overrides[1392] = pack("<4H", 49, 499, 0, 219)
                self.assertEqual(session.read_limiters()[-1].values.threshold_db, 19.5)
                self.assertTrue(session.read_meters()[11].panel_limit)


if __name__ == "__main__":
    unittest.main()
