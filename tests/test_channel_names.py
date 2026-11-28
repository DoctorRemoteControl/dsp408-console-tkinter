import unittest
from unittest.mock import patch

from dsp408_controller.links import TcpLink
from dsp408_controller.protocol import DspError
from dsp408_controller.session import DspSession
from tests.test_session import LoopbackDsp, SimulatedUsb


class ChannelNameTests(unittest.TestCase):
    def test_wire_name_and_full_readback_for_both_profiles(self):
        for firmware, index, address, blocks in (
            ("DSP408 V0104", 2, 296, (5, 6)),
            ("DSP408 V0104", 9, 1096, (21, 22)),
            ("FIR408 V0113P", 11, 1324, (26,)),
        ):
            with (self.subTest(firmware=firmware, index=index), LoopbackDsp(firmware) as peer,
                  TcpLink.open(*peer.server_address) as link):
                peer.dsp.config_overrides[address] = b"Old     "
                session = DspSession(link)
                self.assertEqual(session.channel_names[index], "Old")
                before = session.channel_name_records[index]
                self.assertEqual(before, b"Old     ")
                start = len(peer.dsp.requests)
                self.assertEqual(session.set_channel_name(index, "Front L", before), "verified")
                reads = [(0x27, (block,)) for block in blocks]
                self.assertEqual(peer.dsp.requests[start:], [*reads, (0x3D, (index, *b"Front L\0")), *reads])
                self.assertEqual(session.channel_names[index], "Front L")
                self.assertEqual(session.set_channel_name(index, "", session.channel_name_records[index]), "verified")
                self.assertEqual(session.channel_name_records[index], bytes(8))
                self.assertIsNone(session.channel_names[index])

    def test_raw_padding_only_staleness_exposes_actual_and_sends_no_write(self):
        with LoopbackDsp("DSP408 V0104") as peer, TcpLink.open(*peer.server_address) as link:
            peer.dsp.config_overrides[296] = b"Name    "
            session = DspSession(link)
            before = session.channel_name_records[2]
            peer.dsp.config_overrides[296] = b"Name\0\0\0\0"
            self.assertEqual(session.set_channel_name(2, "Edited", before), "stale")
            self.assertEqual(session.channel_name_records[2], b"Name\0\0\0\0")
            self.assertEqual(session.channel_names[2], "Name")
            self.assertFalse(peer.dsp.received_write)

    def test_matching_label_with_different_raw_bytes_is_a_mismatch(self):
        with (LoopbackDsp("FIR408 V0113P", write_result="mismatch") as peer,
              TcpLink.open(*peer.server_address) as link):
            peer.dsp.config_overrides[16] = b"Front   "
            session = DspSession(link)
            before = session.channel_name_records[0]
            self.assertEqual(session.set_channel_name(0, "Front", before), "mismatch")
            self.assertEqual(session.channel_name_records[0], before)
            self.assertEqual(sum(command == 0x3D for command, _ in peer.dsp.requests), 1)

    def test_invalid_names_and_usb_never_send_a_write(self):
        with LoopbackDsp("FIR408 V0113P") as peer, TcpLink.open(*peer.server_address) as link:
            session = DspSession(link)
            before = session.channel_name_records[0]
            start = len(peer.dsp.requests)
            for name in ("ninechars", "Bühne", "a\nb", "a\0", "x\x7F", None):
                with self.subTest(name=name), self.assertRaisesRegex(DspError, "invalid_channel_name"):
                    session.set_channel_name(0, name, before)
            self.assertEqual(peer.dsp.requests[start:], [])
        usb = SimulatedUsb("FIR408 V0113P")
        session = DspSession(usb)
        self.assertEqual(session.channel_name_records, (None,) * 12)
        start = len(usb.dsp.requests)
        with self.assertRaisesRegex(DspError, "read_only"):
            session.set_channel_name(0, "Front", bytes(8))
        self.assertEqual(usb.dsp.requests[start:], [])

    def test_missing_ack_or_split_readback_requires_reconnect(self):
        for fault, error in (("no-ack", "write_unacknowledged"), ("no-readback", "readback_failed")):
            with (self.subTest(fault=fault), LoopbackDsp("DSP408 V0104", write_result=fault) as peer,
                  TcpLink.open(*peer.server_address) as link, patch("dsp408_controller.session.REQUEST_TIMEOUT", 0.1)):
                peer.dsp.failed_readback_blocks = (6,)
                session = DspSession(link)
                before = session.channel_name_records[2]
                with self.assertRaisesRegex(DspError, error):
                    session.set_channel_name(2, "Stage", before)
                self.assertEqual(sum(command == 0x3D for command, _ in peer.dsp.requests), 1)
                with self.assertRaisesRegex(DspError, "reconnect_required"):
                    session.set_channel_name(2, "Stage", before)
