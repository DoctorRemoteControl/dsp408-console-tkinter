"""Read back link groups over DSP408 and FIR408 LAN and USB sessions."""

from struct import pack
import unittest

from dsp408_controller.links import TcpLink
from dsp408_controller.protocol import DspError, encode_frame
from dsp408_controller.session import DspSession
from tests.test_session import (
    CLASSIC_INPUT_LINKS, CLASSIC_OUTPUT_LINKS, LoopbackDsp, SimulatedUsb, reply, set_classic_link_bank,
)

FIR_INPUT_LINKS = (152, 290, 428, 566)
FIR_OUTPUT_LINKS = (674, 782, 890, 998, 1106, 1214, 1322, 1430)
FIR_VERSIONS = ("FIR408 V0113P", "FIR408 V0115P")


def set_classic_link_groups(dsp):
    set_classic_link_bank(dsp, CLASSIC_INPUT_LINKS, (9, 2, 4, 0))
    set_classic_link_bank(dsp, CLASSIC_OUTPUT_LINKS, (1, 130, 4, 8, 16, 32, 64, 0))


def set_fir_link_groups(dsp):
    for address, word in zip(
        (*FIR_INPUT_LINKS, *FIR_OUTPUT_LINKS), (9, 2, 4, 0, 1, 130, 4, 8, 16, 32, 64, 0), strict=True,
    ):
        dsp.config_overrides[address] = pack("<H", word)


class LinkGroupTests(unittest.TestCase):
    def check_link_groups(self, session, dsp):
        # Change the configuration after connecting to verify that the read uses fresh blocks.
        fir = session.firmware in FIR_VERSIONS
        (set_fir_link_groups if fir else set_classic_link_groups)(dsp)
        start = len(dsp.requests)
        groups = session.read_link_groups()
        self.assertEqual([(group.owner, group.members) for group in groups], [
            (0, (0, 3)), (1, (1,)), (2, (2,)), (0, (0, 3)),
            (4, (4,)), (5, (5, 11)), (6, (6,)), (7, (7,)),
            (8, (8,)), (9, (9,)), (10, (10,)), (5, (5, 11)),
        ])
        indices = (3, 5, 8, 11, 13, 15, 17, 19, 22, 24, 26, 28) if fir else (
            3, 5, 8, 11, 13, 15, 17, 19, 21, 23, 26, 28,
        )
        self.assertEqual(dsp.requests[start:], [(0x27, (block,)) for block in indices])

    def test_reads_groups_over_lan(self):
        for firmware in ("DSP408 V0104", *FIR_VERSIONS):
            with self.subTest(firmware=firmware), LoopbackDsp(firmware) as peer, TcpLink.open(*peer.server_address) as link:
                self.check_link_groups(DspSession(link), peer.dsp)

    def test_reads_groups_over_usb(self):
        for firmware in ("DSP408 V0104", *FIR_VERSIONS):
            with self.subTest(firmware=firmware):
                link = SimulatedUsb(firmware)
                self.check_link_groups(DspSession(link), link.dsp)

    def test_rejects_fir_writes_on_v0115p_lan(self):
        with LoopbackDsp("FIR408 V0115P") as peer, TcpLink.open(*peer.server_address) as link:
            session = DspSession(link)
            with self.assertRaisesRegex(DspError, "read_only"):
                session.set_gain(11, -6)
            self.assertFalse(peer.dsp.received_write)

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

    def test_fir_rejects_truncated_reads_and_keeps_valid_bank_when_other_is_malformed(self):
        for firmware in FIR_VERSIONS:
            with self.subTest(firmware=firmware), LoopbackDsp(firmware) as peer, TcpLink.open(*peer.server_address) as link:
                set_fir_link_groups(peer.dsp)
                session = DspSession(link)
                peer.dsp.config_overrides[1430] = pack("<H", 0x100)
                groups = session.read_link_groups()
                self.assertEqual(groups[3].members, (0, 3))
                self.assertEqual(groups[4:], (None,) * 8)
                peer.reply_overrides[(0x27, (28,))] = encode_frame(reply(0x24, bytes((28,)) + bytes(49)))
                with self.assertRaisesRegex(DspError, "invalid_block"):
                    session.read_link_groups()

    def test_other_firmware_does_not_request_link_blocks(self):
        for firmware in ("DSP408 V0104P", "DSP204 V0104", "DSP206 V0104P"):
            with self.subTest(firmware=firmware):
                link = SimulatedUsb(firmware)
                session = DspSession(link)
                start = len(link.dsp.requests)
                with self.assertRaisesRegex(DspError, "read_only"):
                    session.read_link_groups()
                self.assertEqual(link.dsp.requests[start:], [])
