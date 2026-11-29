"""Read back link groups over classic DSP408 LAN and USB sessions."""

import unittest

from dsp408_controller.links import TcpLink
from dsp408_controller.protocol import DspError, encode_frame
from dsp408_controller.session import DspSession
from tests.test_session import (
    CLASSIC_INPUT_LINKS, CLASSIC_OUTPUT_LINKS, LoopbackDsp, SimulatedUsb, reply, set_classic_link_bank,
)


def set_classic_link_groups(dsp):
    set_classic_link_bank(dsp, CLASSIC_INPUT_LINKS, (9, 2, 4, 0))
    set_classic_link_bank(dsp, CLASSIC_OUTPUT_LINKS, (1, 130, 4, 8, 16, 32, 64, 0))


class LinkGroupTests(unittest.TestCase):
    def check_link_groups(self, session, dsp):
        # Change the configuration after connecting to verify that the read uses fresh blocks.
        set_classic_link_groups(dsp)
        start = len(dsp.requests)
        groups = session.read_link_groups()
        self.assertEqual([(group.owner, group.members) for group in groups], [
            (0, (0, 3)), (1, (1,)), (2, (2,)), (0, (0, 3)),
            (4, (4,)), (5, (5, 11)), (6, (6,)), (7, (7,)),
            (8, (8,)), (9, (9,)), (10, (10,)), (5, (5, 11)),
        ])
        self.assertEqual(dsp.requests[start:], [
            (0x27, (block,)) for block in (3, 5, 8, 11, 13, 15, 17, 19, 21, 23, 26, 28)
        ])

    def test_reads_groups_over_lan(self):
        with LoopbackDsp("DSP408 V0104") as peer, TcpLink.open(*peer.server_address) as link:
            self.check_link_groups(DspSession(link), peer.dsp)

    def test_reads_groups_over_usb(self):
        link = SimulatedUsb("DSP408 V0104")
        self.check_link_groups(DspSession(link), link.dsp)

    def test_bad_bank_cannot_report_an_independent_channel(self):
        link = SimulatedUsb("DSP408 V0104")
        set_classic_link_groups(link.dsp)
        session = DspSession(link)
        for words in ((1, 2, 4, 0), (9, 2, 4, 8), (17, 2, 4, 8), (1, 3, 4, 8)):
            with self.subTest(words=words):
                set_classic_link_bank(link.dsp, CLASSIC_INPUT_LINKS, words)
                groups = session.read_link_groups()
                self.assertEqual(groups[:4], (None,) * 4)
                self.assertEqual(groups[11].members, (5, 11))

    def test_rejects_truncated_final_block_even_after_a_valid_read(self):
        with LoopbackDsp("DSP408 V0104") as peer, TcpLink.open(*peer.server_address) as link:
            set_classic_link_groups(peer.dsp)
            session = DspSession(link)
            self.assertEqual(session.read_link_groups()[11].members, (5, 11))
            peer.reply_overrides[(0x27, (28,))] = encode_frame(reply(0x24, bytes((28,)) + bytes(47)))
            with self.assertRaisesRegex(DspError, "invalid_block"):
                session.read_link_groups()

    def test_other_firmware_does_not_request_link_blocks(self):
        for firmware in ("FIR408 V0113P", "DSP408 V0104P", "DSP204 V0104", "DSP206 V0104P"):
            with self.subTest(firmware=firmware):
                link = SimulatedUsb(firmware)
                session = DspSession(link)
                start = len(link.dsp.requests)
                with self.assertRaisesRegex(DspError, "read_only"):
                    session.read_link_groups()
                self.assertEqual(link.dsp.requests[start:], [])
