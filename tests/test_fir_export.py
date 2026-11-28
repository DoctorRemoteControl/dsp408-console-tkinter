import math
import tempfile
import unittest
from pathlib import Path
from struct import pack, unpack
from unittest.mock import patch

from dsp408_controller.fir_coefficients import save_coefficients
from dsp408_controller.links import TcpLink
from dsp408_controller.protocol import DspError, encode_frame
from dsp408_controller.session import DspSession
from tests.test_session import LoopbackDsp, SimulatedUsb, reply

FIR = "FIR408 V0113P"
STARTS = {0: 0, 1: 2048, 11: 15360}
RAW_VALUES = (pack("<f", -0.0) + bytes.fromhex("01000000fFFF7F7F")
              + b"".join(pack("<f", (tap - 256) / 8192) for tap in range(3, 512)))


def window_data(channel: int) -> dict[int, bytes]:
    # Each export selects only its own 512 slots, even in shared boundary windows.
    start = STARTS[channel]
    storage = b"\xff" * (4 * (start % 13)) + RAW_VALUES
    storage = storage.ljust((len(storage) + 51) // 52 * 52, b"\xff")
    return {start // 13 + offset // 52: storage[offset:offset + 52] for offset in range(0, len(storage), 52)}


class FirExportTests(unittest.TestCase):
    def test_three_channel_slices_preserve_all_finite_float32_words(self):
        with LoopbackDsp(FIR) as peer, TcpLink.open(*peer.server_address) as link:
            session = DspSession(link)
            for channel, first in ((0, 0), (1, 157), (11, 1181)):
                with self.subTest(channel=channel):
                    peer.dsp.fir_window_data = window_data(channel)
                    start = len(peer.dsp.requests)
                    result = session.read_fir_coefficients(channel)
                    self.assertEqual(pack("<512f", *result), RAW_VALUES)
                    self.assertEqual(peer.dsp.requests[start:], [
                        (0x56, (0, number & 255, number >> 8)) for number in range(first, first + 40)
                    ])
            self.assertFalse(peer.dsp.received_write)

    def test_unavailable_blank_partial_invalid_padding_and_nonfinite_values(self):
        with LoopbackDsp(FIR) as peer, TcpLink.open(*peer.server_address) as link:
            session = DspSession(link)
            for index, payload, error in (
                (0, b"\xff" * 52, "fir_coefficients_unavailable"),
                (1, b"\xff" * 52, "fir_coefficients_incomplete"),
                (2, pack("<f", math.inf) + bytes(48), "fir_coefficients_incomplete"),
                (39, bytes(52), "fir_coefficients_incomplete"),
            ):
                with self.subTest(window=index):
                    peer.dsp.fir_window_data = {**window_data(0), index: payload}
                    with self.assertRaisesRegex(DspError, error):
                        session.read_fir_coefficients(0)
            self.assertEqual(len(session.read_meters()), 12)

    def test_wrong_echo_causes_a_timeout_without_retry_or_partial_result(self):
        with (LoopbackDsp(FIR) as peer, TcpLink.open(*peer.server_address) as link,
              patch("dsp408_controller.session.REQUEST_TIMEOUT", 0.05)):
            session = DspSession(link)
            peer.dsp.fir_window_data = window_data(11)
            actual = (0, 1181 & 255, 1181 >> 8)
            peer.reply_overrides[(0x56, actual)] = encode_frame(reply(0x56, bytes((0, 4, 158)) + bytes(52)))
            start = len(peer.dsp.requests)
            with self.assertRaisesRegex(DspError, "fir_coefficients_read_failed"):
                session.read_fir_coefficients(11)
            self.assertEqual(peer.dsp.requests[start:], [(0x56, actual)])
            with self.assertRaisesRegex(DspError, "reconnect_required"):
                session.read_fir_coefficients(11)

    def test_unsupported_device_transport_channel_and_preset_gate(self):
        usb = SimulatedUsb(FIR)
        session = DspSession(usb)
        start = len(usb.dsp.requests)
        with self.assertRaisesRegex(DspError, "fir_export_requires_lan"):
            session.read_fir_coefficients(0)
        self.assertEqual(usb.dsp.requests[start:], [])
        for firmware, index in (("DSP408 V0104", 0), (FIR, 2)):
            with (self.subTest(firmware=firmware), LoopbackDsp(firmware) as peer,
                  TcpLink.open(*peer.server_address) as link):
                session = DspSession(link)
                start = len(peer.dsp.requests)
                with self.assertRaisesRegex(DspError, "fir_export_unsupported"):
                    session.read_fir_coefficients(index)
                self.assertEqual(peer.dsp.requests[start:], [])
        with LoopbackDsp(FIR) as peer, TcpLink.open(*peer.server_address) as link:
            peer.dsp.preset_flags[0] = 0xFF
            peer.dsp.preset_names[0] = b"Stage"
            session = DspSession(link)
            self.assertEqual(session.recall_preset(session.read_presets().slots[1])[0], "verified")
            start = len(peer.dsp.requests)
            with self.assertRaisesRegex(DspError, "preset_waiting_for_meter"):
                session.read_fir_coefficients(0)
            self.assertEqual(peer.dsp.requests[start:], [])

    def test_export_is_512_plain_text_values_roundtripping_signed_zero_and_float_limits(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder, "test.txt")
            save_coefficients(path, unpack("<512f", RAW_VALUES))
            lines = path.read_text(encoding="utf-8").splitlines()
            self.assertEqual(len(lines), 512)
            self.assertEqual(lines[0], "-0.0")
            self.assertEqual(pack("<512f", *map(float, lines)), RAW_VALUES)

    def test_failed_save_preserves_existing_destination_and_removes_temporary_file(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder, "existing.txt")
            path.write_text("previous contents", encoding="utf-8")
            with patch("dsp408_controller.fir_coefficients.os.replace", side_effect=PermissionError):
                with self.assertRaises(PermissionError):
                    save_coefficients(path, (0.0,) * 512)
            self.assertEqual(path.read_text(encoding="utf-8"), "previous contents")
            self.assertEqual(list(Path(folder).iterdir()), [path])
