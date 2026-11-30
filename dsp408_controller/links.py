"""TCP and Linux hidraw links for DSP request and response payloads."""

import os
import re
import select
import socket
import stat
import struct
import sys
from collections import deque
from dataclasses import dataclass
from ipaddress import ip_address
from pathlib import Path
from time import monotonic
from typing import Protocol

from .equalizer import FILTER_TYPES, MAX_Q_SELECTOR, peq_band_count
from .compressors import COMPRESSOR_TYPES
from .limiters import RATIO_LABELS
from .presets import USB_PRESET_FIRMWARE, slot_count
from .protocol import (
    CHANNELS, CLASSIC_FIRMWARE, CROSSOVER_MODES, CROSSOVER_Q_MAX, DELAY_RAW_MAX, FIR_FIRMWARE, FIRST_OUTPUT,
    MINI_CHANNEL_COUNT, MINI_FIRMWARE, PRESET_NAME_SIZE, START,
    DspError, FrameDecoder, decode_frame, encode_frame,
)

USB_NODE = re.compile(r"hidraw[0-9]+")
USB_ID = "HID_ID=0003:00000168:00000821"
USB_DESCRIPTOR = bytes.fromhex("05010900a101150025ff19012908954075088102190129089102c0")
REPORT_SIZE = 64
USB_EDIT_SIZES = {
    FIR_FIRMWARE: {0x30: 19, 0x31: 9, 0x32: 9, 0x33: 13, 0x34: 7, 0x35: 6, 0x36: 6, 0x38: 7,
                   0x3E: 13, 0x3F: 15, 0x4C: 6},
    CLASSIC_FIRMWARE: {0x30: 15, 0x33: 13, 0x3E: 13, 0x3F: 13},
}


class Link(Protocol):
    usb: bool

    def send(self, data: bytes, deadline: float) -> None: ...
    def receive(self, deadline: float) -> bytes: ...


def remaining(deadline: float) -> float:
    seconds = deadline - monotonic()
    if seconds <= 0:
        raise TimeoutError
    return seconds


class TcpLink:
    usb = False

    def __init__(self, sock: socket.socket):
        self.socket = sock
        self.decoder = FrameDecoder(strict=True)
        self.messages: deque[bytes] = deque()

    @classmethod
    def open(cls, host: str, port: int) -> "TcpLink":
        try:
            ip_address(host)
        except ValueError as exc:
            raise DspError("invalid_address") from exc
        if not isinstance(port, int) or not 1 <= port <= 65535:
            raise DspError("invalid_port")
        try:
            sock = socket.create_connection((host, port), timeout=2.0)
        except TimeoutError as exc:
            raise DspError("connect_timeout") from exc
        try:
            sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        except OSError:
            sock.close()
            raise
        return cls(sock)

    @property
    def endpoint(self) -> tuple[str, int]:
        host, port, *ipv6 = self.socket.getpeername()
        if ipv6 and ipv6[1]:
            host += f"%{ipv6[1]}"
        return host, port

    def send(self, data: bytes, deadline: float) -> None:
        self.socket.settimeout(remaining(deadline))
        self.socket.sendall(encode_frame(data))

    def receive(self, deadline: float) -> bytes:
        remaining(deadline)
        while not self.messages:
            self.socket.settimeout(remaining(deadline))
            data = self.socket.recv(4096)
            if not data:
                raise DspError("link_closed")
            self.messages.extend(self.decoder.feed(data))
        return self.messages.popleft()

    def discard_pending(self) -> None:
        # Replies already waiting cannot belong to the next request.
        self.messages.clear()
        deadline = monotonic() + 0.25
        for _ in range(16):
            if not self.decoder.pending and not select.select([self.socket], [], [], 0)[0]:
                return
            try:
                self.socket.settimeout(remaining(deadline))
                data = self.socket.recv(4096)
            except TimeoutError as exc:
                raise DspError("pending_replies") from exc
            if not data:
                raise DspError("link_closed")
            self.decoder.feed(data)
        raise DspError("pending_replies")

    def __enter__(self) -> "TcpLink":
        return self

    def __exit__(self, *_exc) -> None:
        self.socket.close()


@dataclass(frozen=True)
class UsbDevice:
    path: str
    name: str
    accessible: bool


def list_usb_devices(root: Path = Path("/sys/class/hidraw")) -> list[UsbDevice]:
    if not sys.platform.startswith("linux"):
        return []
    devices = []
    for entry in sorted(root.glob("hidraw*")):
        if not USB_NODE.fullmatch(entry.name):
            continue
        device = entry / "device"
        try:
            metadata = (device / "uevent").read_text(errors="replace").splitlines()
            if USB_ID not in metadata or (device / "report_descriptor").read_bytes() != USB_DESCRIPTOR:
                continue
        except (FileNotFoundError, PermissionError):
            # A device may be unplugged while the list is refreshed.
            continue
        path = "/dev/" + entry.name
        name = next((line[9:] for line in metadata if line.startswith("HID_NAME=")), "")
        devices.append(UsbDevice(path, name or "USB DSP", os.access(path, os.R_OK | os.W_OK)))
    return devices


def hid_check(fd: int) -> None:
    import fcntl

    def read_ioctl(number: int, size: int) -> bytearray:
        # _IOR('H', number, size) from linux/hidraw.h on generic Linux ABIs.
        buffer = bytearray(size)
        fcntl.ioctl(fd, (2 << 30) | (size << 16) | (ord("H") << 8) | number, buffer)
        return buffer

    if not stat.S_ISCHR(os.fstat(fd).st_mode):
        raise DspError("unsupported_usb")
    if struct.unpack("=IHH", read_ioctl(0x03, 8)) != (3, 0x0168, 0x0821):
        raise DspError("unsupported_usb")
    if struct.unpack("=I", read_ioctl(0x01, 4))[0] != len(USB_DESCRIPTOR):
        raise DspError("unsupported_usb")

    # HIDIOCGRDESC is _IOR but consumes the requested size in the struct header.
    descriptor = bytearray(4100)
    struct.pack_into("=I", descriptor, 0, len(USB_DESCRIPTOR))
    fcntl.ioctl(fd, (2 << 30) | (len(descriptor) << 16) | (ord("H") << 8) | 0x02, descriptor)
    if (struct.unpack_from("=I", descriptor)[0] != len(USB_DESCRIPTOR)
            or descriptor[4:4 + len(USB_DESCRIPTOR)] != USB_DESCRIPTOR):
        raise DspError("unsupported_usb")


def wait_hid(fd: int, sending: bool, deadline: float) -> None:
    # poll supports hidraw descriptors above select()'s FD_SETSIZE.
    poll = select.poll()
    events = select.POLLOUT if sending else select.POLLIN
    poll.register(fd, events)
    while True:
        ready = poll.poll(max(1, round(remaining(deadline) * 1000)))
        if not ready:
            continue
        flags = ready[0][1]
        if flags & (select.POLLHUP | select.POLLERR | select.POLLNVAL):
            raise DspError("link_closed")
        if flags & events:
            return


def usb_endpoint(path: str) -> tuple[str, int] | None:
    if not isinstance(path, str) or not path.startswith("/dev/") or not USB_NODE.fullmatch(path[5:]):
        return None
    device = Path("/sys/class/hidraw") / path[5:] / "device"
    try:
        # A replug can change the hidraw number without changing the USB port.
        return str(device.resolve(strict=True).parent), 0
    except OSError:
        return None


class HidLink:
    usb = True

    def __init__(self, fd: int, endpoint: tuple[str, int] | None = None):
        self.fd = fd
        self.endpoint = endpoint

    @classmethod
    def open(cls, path: str) -> "HidLink":
        if not sys.platform.startswith("linux") or not path.startswith("/dev/") or not USB_NODE.fullmatch(path[5:]):
            raise DspError("unsupported_usb")
        try:
            fd = os.open(path, os.O_RDWR | os.O_NONBLOCK | os.O_CLOEXEC | os.O_NOFOLLOW)
        except PermissionError as exc:
            raise DspError("usb_permission") from exc
        try:
            hid_check(fd)
        except BaseException:
            os.close(fd)
            raise
        return cls(fd, usb_endpoint(path))

    def send(self, data: bytes, deadline: float) -> None:
        simple = len(data) == 4 and data[:3] == b"\x00\x01\x01" and data[3] in (0x10, 0x13, 0x2C, 0x40)
        block = len(data) == 5 and data[:4] == b"\x00\x01\x02\x27" and data[4] < 32
        if not (simple or block):
            raise DspError("unsupported_usb_request")
        self._send_report(data, deadline)

    def send_channel_edit(self, data: bytes, deadline: float, *, firmware: str) -> None:
        if len(data) < 6 or data[:2] != b"\x00\x01" or data[2] != len(data) - 3:
            raise DspError("unsupported_usb_request")
        command, channel = data[3:5]
        if len(data) != USB_EDIT_SIZES.get(firmware, {}).get(command) or channel >= len(CHANNELS):
            raise DspError("unsupported_usb_request")
        if command == 0x4C:
            valid = channel >= FIRST_OUTPUT and data[5] in (0, 1)
        elif command == 0x3E:
            attack, release, hold, threshold = struct.unpack_from("<4H", data, 5)
            valid = channel < FIRST_OUTPUT and attack < 999 and 9 <= release < 3000 and 9 <= hold < 999 and threshold <= 180
        elif command in (0x30, 0x3F):
            fir_compressor = firmware == FIR_FIRMWARE and command == 0x30
            has_ratio = command == 0x30 or firmware == FIR_FIRMWARE
            offset = 7 if has_ratio else 5
            attack, release, knee, threshold = struct.unpack_from("<4H", data, offset)
            valid = ((channel < FIRST_OUTPUT) == fir_compressor and attack < 999 and 9 <= release < 3000
                     and knee <= 12 and threshold <= 220)
            if has_ratio:
                valid = valid and int.from_bytes(data[5:7], "little") < len(RATIO_LABELS)
            if fir_compressor:
                frequency, _context, kind = struct.unpack_from("<HBB", data, 15)
                valid = valid and frequency <= 300 and kind < len(COMPRESSOR_TYPES)
        elif command in (0x31, 0x32):
            frequency, mode, q = struct.unpack_from("<HBB", data, 5)
            valid = channel >= FIRST_OUTPUT and frequency <= 300 and mode < len(CROSSOVER_MODES) and q <= CROSSOVER_Q_MAX
        elif command == 0x33:
            band, gain, frequency, q, filter_type, bypass = struct.unpack_from("<BHHBBB", data, 5)
            valid = (band < peq_band_count(channel) and gain <= 240 and frequency <= 300
                     and q <= MAX_Q_SELECTOR and filter_type < len(FILTER_TYPES) and bypass <= 1)
        elif command in (0x34, 0x38):
            maximum = 400 if command == 0x34 else DELAY_RAW_MAX
            valid = int.from_bytes(data[5:], "little") <= maximum
        else:
            valid = data[5] <= 1
        if not valid:
            raise DspError("unsupported_usb_request")
        self._send_report(data, deadline)

    def send_fir_channel_edit(self, data: bytes, deadline: float, *, firmware: str) -> None:
        if firmware != FIR_FIRMWARE:
            raise DspError("unsupported_usb_request")
        self.send_channel_edit(data, deadline, firmware=firmware)

    def send_preset_read(self, data: bytes, deadline: float, *, firmware: str) -> None:
        directory = data in (b"\x00\x01\x01\x14", b"\x00\x01\x01\x22")
        slot_name = len(data) == 5 and data[:4] == b"\x00\x01\x02\x29" and data[4] < slot_count(firmware)
        if firmware not in USB_PRESET_FIRMWARE or not (directory or slot_name):
            raise DspError("unsupported_usb_request")
        self._send_report(data, deadline)

    def send_preset_write(self, data: bytes, deadline: float, *, firmware: str) -> None:
        count = slot_count(firmware)
        finish = data == b"\x00\x01\x01\x12"
        recall = len(data) == 5 and data[:4] == b"\x00\x01\x02\x20" and data[4] <= count
        store = len(data) == 5 and data[:4] == b"\x00\x01\x02\x21" and 1 <= data[4] <= count
        name = (len(data) == 4 + PRESET_NAME_SIZE and data[:4] == b"\x00\x01\x0f\x26"
                and bool(data[4:].rstrip(b" ")) and all(0x20 <= byte <= 0x7E for byte in data[4:]))
        if firmware not in USB_PRESET_FIRMWARE or not (finish or recall or store or name):
            raise DspError("unsupported_usb_request")
        self._send_report(data, deadline)

    def send_mini_link_edit(self, data: bytes, deadline: float, *, firmware: str) -> None:
        read_or_finish = data in (b"\x00\x01\x01\x14", b"\x00\x01\x01\x12")
        row = (len(data) == 6 and data[:4] == b"\x00\x01\x03\x3b"
               and data[4] < MINI_CHANNEL_COUNT and data[5] <= 0x0F)
        if row:
            bit = 1 << (data[4] % FIRST_OUTPUT)
            mask = data[5]
            row = mask == 0 or (mask & bit != 0 and mask & (bit - 1) == 0)
        if firmware not in MINI_FIRMWARE or not (read_or_finish or row):
            raise DspError("unsupported_usb_request")
        self._send_report(data, deadline)

    def _send_report(self, data: bytes, deadline: float) -> None:
        report = b"\x00" + encode_frame(data).ljust(REPORT_SIZE, b"\x00")
        while True:
            wait_hid(self.fd, True, deadline)
            try:
                written = os.write(self.fd, report)
            except BlockingIOError:
                continue
            if written != len(report):
                raise DspError("short_usb_write")
            return

    def receive(self, deadline: float) -> bytes:
        while True:
            wait_hid(self.fd, False, deadline)
            try:
                report = os.read(self.fd, REPORT_SIZE + 1)
            except BlockingIOError:
                continue
            if not report:
                raise DspError("link_closed")
            if not 9 <= len(report) <= REPORT_SIZE or not report.startswith(START + b"\x01\x00"):
                continue
            payload = decode_frame(report[:report[4] + 8])
            if payload is not None:
                return payload

    def __enter__(self) -> "HidLink":
        return self

    def __exit__(self, *_exc) -> None:
        os.close(self.fd)
