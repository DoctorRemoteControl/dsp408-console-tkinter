import tempfile
import unittest
from collections import deque
from pathlib import Path
from struct import pack
from unittest.mock import patch

from dsp408_controller.links import HidLink, USB_DESCRIPTOR, list_usb_devices
from dsp408_controller.protocol import DspError, decode_frame, encode_frame
from dsp408_controller.session import DspSession
from tests.test_session import SimulatedDsp


class UsbTests(unittest.TestCase):
    def test_discovery_filters_hardware_id_and_descriptor(self):
        with tempfile.TemporaryDirectory() as root:
            root = Path(root)
            for index, identity, descriptor in (
                (0, "0003:00000168:00000821", USB_DESCRIPTOR),
                (1, "0005:00000168:00000821", USB_DESCRIPTOR),
                (2, "0003:00000168:00000821", USB_DESCRIPTOR + b"\x00"),
            ):
                device = root / f"hidraw{index}" / "device"
                device.mkdir(parents=True)
                (device / "uevent").write_text(f"HID_ID={identity}\nHID_NAME=Musicrown DSP\n")
                (device / "report_descriptor").write_bytes(descriptor)
            with patch("dsp408_controller.links.os.access", return_value=False):
                devices = list_usb_devices(root)
            self.assertEqual([(d.path, d.name, d.accessible) for d in devices],
                             [("/dev/hidraw0", "Musicrown DSP", False)])

    def test_usb_report_is_padded_and_reads_ignore_report_residue(self):
        link = HidLink(17)
        payload = b"\x01\x00\x01\x40"
        frame = encode_frame(payload)
        deadline = float("inf")
        with patch("dsp408_controller.links.wait_hid"), \
             patch("dsp408_controller.links.os.write", return_value=65) as write, \
             patch("dsp408_controller.links.os.read", return_value=frame.ljust(64, b"f")):
            link.send(b"\x00\x01\x01\x40", deadline)
            self.assertEqual(link.receive(deadline), payload)
        write.assert_called_once_with(17, b"\x00" + encode_frame(b"\x00\x01\x01\x40").ljust(64, b"\x00"))

    def test_usb_rejects_parameter_write_and_invalid_paths(self):
        with patch("dsp408_controller.links.os.write") as write:
            with self.assertRaises(DspError):
                HidLink(17).send(bytes.fromhex("000104340bdc00"), 0)
            write.assert_not_called()
        with self.assertRaises(DspError):
            HidLink.open("/dev/./hidraw0")

    def test_channel_details_use_existing_hid_configuration_reports(self):
        dsp = SimulatedDsp("DSP408 V0104")
        dsp.config_overrides = {150: pack("<HH", 1, 96), 698: pack("<HHBB", 170, 300, 10, 20)}
        replies = deque()

        def write(_fd, report):
            self.assertEqual(len(report), 65)
            self.assertEqual(report[0], 0)
            request = decode_frame(report[1:report[5] + 9])
            replies.append(encode_frame(dsp.respond(request)).ljust(64, b"\xff"))
            return len(report)

        with patch("dsp408_controller.links.wait_hid"), \
             patch("dsp408_controller.links.os.write", side_effect=write), \
             patch("dsp408_controller.links.os.read", side_effect=lambda *_: replies.popleft()):
            session = DspSession(HidLink(17))
            self.assertEqual(len(session.read_meters()), 12)
        self.assertEqual(session.settings[0].delay_ms, 1)
        self.assertEqual(session.crossovers[5][1].mode, 20)
        self.assertFalse(replies)
        self.assertFalse(dsp.received_write)

    def test_fir_usb_out8_gain_requires_ack_and_readback(self):
        for fault in ("normal", "mismatch", "no-ack", "no-readback"):
            with self.subTest(fault=fault):
                dsp = SimulatedDsp("FIR408 V0113P", write_result=fault)
                replies = deque()

                def write(_fd, report):
                    request = decode_frame(report[1:report[5] + 9])
                    reply = dsp.respond(request)
                    if reply is not None:
                        replies.append(encode_frame(reply))
                    return len(report)

                def read(*_args):
                    if not replies:
                        raise TimeoutError
                    return replies.popleft()

                with patch("dsp408_controller.links.wait_hid"), \
                     patch("dsp408_controller.links.os.write", side_effect=write), \
                     patch("dsp408_controller.links.os.read", side_effect=read):
                    session = DspSession(HidLink(17))
                    dsp.requests.clear()
                    with self.assertRaisesRegex(DspError, "read_only"):
                        session.set_gain(10, -4.5)
                    with self.assertRaisesRegex(DspError, "read_only"):
                        session.set_mute(11, False)
                    self.assertEqual(dsp.requests, [])
                    if fault == "no-ack":
                        with self.assertRaisesRegex(DspError, "write_unacknowledged"):
                            session.set_gain(11, -4.5)
                    elif fault == "no-readback":
                        with self.assertRaisesRegex(DspError, "readback_failed"):
                            session.set_gain(11, -4.5)
                    else:
                        self.assertEqual(session.set_gain(11, -4.5), fault == "normal")
                        self.assertEqual(session.settings[11].gain_db, -4.5 if fault == "normal" else -6.0)
                    expected = [(0x34, (11, 235, 0))]
                    if fault != "no-ack":
                        expected.append((0x27, (28,)))
                    self.assertEqual(dsp.requests, expected)

    def test_usb_rejects_regular_file_before_ioctl_can_validate_it(self):
        import fcntl

        with tempfile.TemporaryFile() as foreign, \
             patch("dsp408_controller.links.os.open", return_value=foreign.fileno()), \
             patch("dsp408_controller.links.os.close") as close, \
             patch.object(fcntl, "ioctl") as ioctl:
            with self.assertRaises(DspError):
                HidLink.open("/dev/hidraw0")
            ioctl.assert_not_called()
            close.assert_called_once_with(foreign.fileno())
