from math import log10
import unittest

from dsp408_controller.links import TcpLink
from dsp408_controller.protocol import DspError
from dsp408_controller.session import DspSession
from tests.test_session import LoopbackDsp, SimulatedUsb


class MiniMetersTest(unittest.TestCase):
    def test_both_usb_models_decode_eight_q27_channels_and_independent_aggregate_flags(self):
        for firmware in ('4x4MINI V010', '4x4MINIPRO V010'):
            with self.subTest(firmware=firmware):
                link = SimulatedUsb(firmware)
                link.dsp.meter_overrides = {
                    0: bytes.fromhex('00 08 00 ff ff ff 00 02 00 00 90 00'),
                    24: bytes((0xF7, 2, 1)),
                }
                link.dsp.config_overrides = {170: b'\x01', 244: b'\x00', 318: b'\xff', 392: b'\x01'}
                session = DspSession(link)
                meters = session.read_meters()
                self.assertEqual(session.firmware, firmware)
                self.assertEqual(len(meters), 8)
                self.assertAlmostEqual(meters[0].level_db, 0.0)
                self.assertAlmostEqual(meters[1].level_db, 20 * log10(1e-6 / 2**27))
                self.assertAlmostEqual(meters[2].level_db, -12.0412, places=4)
                self.assertAlmostEqual(meters[3].level_db, 25.10545, places=5)
                self.assertTrue(all(m.clip is None and m.limiter is None for m in meters))
                self.assertEqual([m.panel_limit for m in meters[4:]], [True, False, True, False])
                self.assertEqual([m.output_dynamics_raw for m in meters],
                                 [None, None, None, None, True, True, True, False])
                self.assertEqual(session.mini_input_flags, (None, True))
                link.dsp.meter_overrides[24] = bytes((0, 1, 2))
                self.assertEqual(len(session.read_meters()), 8)
                self.assertEqual(session.mini_input_flags, (True, None))
                self.assertEqual(link.dsp.requests, [(0x10, ()), (0x13, ())]
                                 + [(0x27, (block,)) for block in (3, 4, 6, 7)] + [(0x40, ())] * 2)
                with self.assertRaisesRegex(DspError, 'read_only'):
                    session.set_gain(0, -6)
                with self.assertRaisesRegex(DspError, 'read_only'):
                    session.set_mute(4, True)

    def test_identified_mini_rejects_lan_before_configuration_reads(self):
        for firmware in ('4x4MINI V010', '4x4MINIPRO V010'):
            with self.subTest(firmware=firmware), LoopbackDsp(firmware) as peer:
                with TcpLink.open(*peer.server_address) as link:
                    with self.assertRaisesRegex(DspError, 'mini_usb_only'):
                        DspSession(link)
                self.assertEqual(peer.dsp.requests, [(0x10, ()), (0x13, ())])
