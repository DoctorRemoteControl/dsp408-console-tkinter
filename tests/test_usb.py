import tempfile
import unittest
from collections import deque
from contextlib import contextmanager
from pathlib import Path
from struct import pack
from unittest.mock import patch

from dsp408_controller.equalizer import PeqValues
from dsp408_controller.links import HidLink, USB_DESCRIPTOR, list_usb_devices
from dsp408_controller.protocol import DspError, decode_frame, encode_frame
from dsp408_controller.session import DspSession
from tests.test_session import FIR_OUTPUT_LINKS, SimulatedDsp, set_classic_link_bank, set_unlinked_fir_crossovers


@contextmanager
def fir_hid_session(dsp):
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
        yield DspSession(HidLink(17))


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

    def test_native_preset_directory_reads_are_identity_and_slot_bound(self):
        link = HidLink(17)
        with patch.object(link, "_send_report") as send:
            for firmware, last_slot in (("4x4MINIPRO V010", "1d"), ("FIR408 V0113P", "12")):
                for raw in ("00010114", "00010122", "00010229" + last_slot):
                    packet = bytes.fromhex(raw)
                    link.send_preset_read(packet, 1, firmware=firmware)
                    send.assert_called_with(packet, 1)
            send.reset_mock()
            for firmware, raw in (("4x4MINI V010", "000102291e"), ("4x4MINI V010", "0001022000"),
                                  ("FIR408 V0113P", "0001022913"), ("FIR408 V0115P", "0001022913"),
                                  ("unknown", "00010122")):
                with self.subTest(firmware=firmware, raw=raw), self.assertRaises(DspError):
                    link.send_preset_read(bytes.fromhex(raw), 1, firmware=firmware)
            send.assert_not_called()

    def test_native_preset_write_rejects_out_of_range_selectors_and_invalid_names(self):
        link = HidLink(17)
        with patch.object(link, "_send_report") as send:
            for firmware, request in (
                ("4x4MINI V010", bytes.fromhex("000103201e00")),
                ("4x4MINI V010", bytes.fromhex("000102201f")),
                ("4x4MINI V010", bytes.fromhex("0001022100")),
                ("4x4MINI V010", bytes.fromhex("000102211f")),
                ("4x4MINI V010", bytes.fromhex("00010f26") + b" " * 14),
                ("4x4MINI V010", bytes.fromhex("00010f26") + b"\0" + b" " * 13),
                ("FIR408 V0113P", bytes.fromhex("0001022014")),
                ("unknown", bytes.fromhex("0001022000")),
            ):
                with self.subTest(firmware=firmware, request=request), self.assertRaisesRegex(DspError, "unsupported_usb_request"):
                    link.send_preset_write(request, 1, firmware=firmware)
            send.assert_not_called()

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
                set_unlinked_fir_crossovers(dsp)
                with fir_hid_session(dsp) as session:
                    dsp.requests.clear()
                    if fault == "no-ack":
                        with self.assertRaisesRegex(DspError, "write_unacknowledged"):
                            session.set_gain(11, -4.5)
                    elif fault == "no-readback":
                        with self.assertRaisesRegex(DspError, "readback_failed"):
                            session.set_gain(11, -4.5)
                    elif fault == "mismatch":
                        with self.assertRaisesRegex(DspError, "scalar_unverified"):
                            session.set_gain(11, -4.5)
                        with self.assertRaisesRegex(DspError, "reconnect_required"):
                            session.read_meters()
                    else:
                        self.assertTrue(session.set_gain(11, -4.5))
                        self.assertEqual(session.settings[11].gain_db, -4.5)
                    expected = [(0x34, (11, 235, 0))]
                    if fault != "no-ack":
                        expected.append((0x27, (28,)))
                    writes = [request for request in dsp.requests if request[0] == 0x34]
                    self.assertEqual(writes, expected[:1])
                    start = dsp.requests.index(expected[0])
                    self.assertEqual(dsp.requests[start:start + len(expected)], expected)

    def test_fir_usb_channel_edits_read_back_the_dsp_values(self):
        dsp = SimulatedDsp("FIR408 V0113P")
        set_unlinked_fir_crossovers(dsp)
        dsp.config_overrides[1344] = pack("<HHBBBB", 100, 214, 0, 13, 24, 36)
        with fir_hid_session(dsp) as session:
            self.assertTrue(session.set_mute(11, False))
            self.assertFalse(session.settings[11].muted)
            self.assertTrue(session.set_polarity(0, True))
            self.assertTrue(session.settings[0].polarity_inverted)
            self.assertTrue(session.set_delay(0, 1.0))
            self.assertEqual(session.settings[0].delay_ms, 1.0)
            before = session.crossovers[11]
            self.assertTrue(session.set_crossover(11, 0, 1000, 10, before))
            self.assertEqual(session.crossovers[11][1], before[1])
            self.assertTrue(session.set_crossover(11, 1, 20160, 20, session.crossovers[11]))
            band = session.read_peq(11)[0]
            status, readback = session.set_peq(11, 0, PeqValues(1000, -2, band.q, "peak", True), band)
            self.assertEqual(status, "verified")
            self.assertEqual(readback.gain_db, -2)
            self.assertTrue(readback.bypassed)
            self.assertEqual(session.set_fir_mode(11, "fir", "iir"), "verified")

    def test_fir_usb_rejects_linked_channels_before_sending_a_write(self):
        dsp = SimulatedDsp("FIR408 V0113P")
        set_classic_link_bank(dsp, FIR_OUTPUT_LINKS, (1, 2, 4, 8, 16, 32, 192, 0))
        with fir_hid_session(dsp) as session:
            with self.assertRaisesRegex(DspError, "scalar_linked"):
                session.set_gain(11, -4.5)
            band = session.read_peq(11)[0]
            with self.assertRaisesRegex(DspError, "peq_linked"):
                session.set_peq(11, 0, PeqValues(1000, -2, band.q, "peak", True), band)
        self.assertFalse(dsp.received_write)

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
