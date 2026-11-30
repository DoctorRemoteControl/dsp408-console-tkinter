import socket
import socketserver
import struct
import threading
import unittest
from unittest.mock import patch
from collections import Counter, deque
from contextlib import nullcontext

from dsp408_controller.links import TcpLink
from dsp408_controller.protocol import DspError, FrameDecoder, encode_frame
from dsp408_controller.session import DspSession


def reply(command, data=b""):
    return bytes((1, 0, len(data) + 1, command)) + data


CLASSIC_INPUT_LINKS = (154, 294, 434, 574)
CLASSIC_OUTPUT_LINKS = (678, 782, 886, 990, 1094, 1198, 1302, 1406)
FIR_OUTPUT_LINKS = (674, 782, 890, 998, 1106, 1214, 1322, 1430)
FIR_GAIN_ADDRESSES = (146, 284, 422, 560, 668, 776, 884, 992, 1100, 1208, 1316, 1424)


def set_classic_link_bank(dsp, addresses, words):
    for address, word in zip(addresses, words, strict=True):
        dsp.config_overrides[address] = struct.pack("<H", word)


def set_unlinked_classic_crossovers(dsp):
    for addresses in (CLASSIC_INPUT_LINKS, CLASSIC_OUTPUT_LINKS):
        set_classic_link_bank(dsp, addresses, (1 << index for index in range(len(addresses))))


def set_unlinked_fir_crossovers(dsp):
    set_classic_link_bank(dsp, (152, 290, 428, 566), (1, 2, 4, 8))
    set_classic_link_bank(dsp, FIR_OUTPUT_LINKS, (1, 2, 4, 8, 16, 32, 64, 128))


class SimulatedDsp:
    def __init__(self, firmware, drop_replies=(), write_result="normal"):
        self.dropped_replies = Counter(drop_replies)
        self.firmware = firmware
        self.fir = firmware.startswith("FIR")
        self.mini = firmware.startswith("4x4MINI")
        self.native_preset_usb = False
        self.requests = []
        self.config_overrides = {}
        self.fir_window_data = {}
        self.write_result = write_result
        self.failed_readback_blocks = (27, 28)
        self.received_write = False
        self.out8_raw = 220
        self.out8_muted = True
        self.active_slot = 0
        self.preset_flags = bytearray(30 if self.mini else 19 if self.fir else 20)
        self.preset_names = {}
        self.preset_configurations = {}
        self.pending_preset_name = None
        self.received_flash_write = False
        self.meter_overrides = {}

    def respond(self, request):
        command, *args = request[3:]
        key = (command, tuple(args))
        self.requests.append(key)
        if self.dropped_replies[key]:
            self.dropped_replies[key] -= 1
            return None
        if command == 0x10:
            return reply(command, b"\x33")
        if command == 0x13:
            return reply(command, self.firmware.encode("ascii"))
        if command == 0x2C:
            return reply(command, bytes(7 if self.fir else 6))
        if command == 0x22:
            return reply(command, self.preset_flags)
        if command == 0x14:
            return reply(command, bytes((self.active_slot,)))
        if command == 0x29:
            label = self.preset_names.get(args[0], b"")
            return reply(command, bytes(args) + label.ljust(14, b" "))
        if command == 0x20:
            self.received_write = True
            self.active_slot, = args
            name = self.preset_names[self.active_slot - 1] if self.active_slot else b"Default Preset"
            self.config_overrides = {2: name.ljust(14, b" "), **self.preset_configurations.get(self.active_slot, {})}
            if self.mini:
                self.config_overrides[420] = bytes(4)
                self.config_overrides[428] = bytes(2)
            return None if self.write_result == "no-ack" else reply(1)
        if command == 0x26:
            self.pending_preset_name = bytes(args)
            self.config_overrides[2] = self.pending_preset_name
            if self.write_result == "changed-after-name":
                self.preset_flags[0] = 0xFF
            if not (self.fir or self.mini or self.native_preset_usb) or self.write_result == "bare-name-ack":
                return reply(1)
            ack_name = b"Wrong".ljust(14, b" ") if self.write_result == "bad-name-ack" else self.pending_preset_name
            return reply(1, bytes((self.active_slot,)) + ack_name)
        if command == 0x21:
            self.received_flash_write = True
            self.received_write = True
            number, = args
            if self.write_result != "missing-flag":
                self.preset_flags[number - 1] = 0xFF
            name = b"Wrong" if self.write_result == "wrong-stored-name" else self.pending_preset_name
            self.preset_names[number - 1] = name
            if self.mini or self.native_preset_usb:
                self.preset_configurations[number] = dict(self.config_overrides)
            if (self.fir or self.mini or self.native_preset_usb) and self.write_result != "wrong-store-slot":
                self.active_slot = number
            return None if self.write_result == "no-flash-ack" else reply(1)
        if command == 0x56:
            window = args[1] + 256 * args[2]
            return reply(command, bytes((args[0], args[2], args[1])) + self.fir_window_data.get(window, bytes(52)))
        if command == 0x27:
            index, = args
            if self.received_write and self.write_result == "no-readback" and index in self.failed_readback_blocks:
                return None
            size = 6 if index == 31 else 48 if index == 28 and not self.fir else 50
            if self.firmware.startswith("DSP204 V0104") and index == 14:
                size = 24
            elif self.firmware.startswith("DSP206 V0104") and index == 18:
                size = 28
            elif self.firmware.startswith("4x4MINI") and index == 9:
                size = 30
            block = bytearray(size)
            if index == 28:
                gain = 24 if self.fir else 0
                block[gain:gain + 2] = self.out8_raw.to_bytes(2, "little")
                block[34 if self.fir else 10] = 0x80 if self.out8_muted else 0
            for address, value in self.config_overrides.items():
                start = max(index * 50, address)
                end = min(index * 50 + len(block), address + len(value))
                if start < end:
                    block[start - index * 50:end - index * 50] = value[start - address:end - address]
            return reply(0x24, bytes((index,)) + block)
        if command in (0x34, 0x35, 0x38) and self.firmware in (
            "DSP204 V0104", "DSP204 V0104P", "DSP206 V0104", "DSP206 V0104P",
        ):
            self.received_write = True
            selector, *value = args
            if command == 0x35:
                start = (696 if self.firmware.startswith("DSP204") else 896) + 2 * (selector >= 2)
                mask = 1 << (selector if selector < 2 else selector - 2)
                word = int.from_bytes(self.config_overrides.get(start, bytes(2)), "little")
                word = word | mask if value[0] else word & ~mask
                if self.write_result == "compact-mute-mismatch":
                    word ^= 0x8000
                self.config_overrides[start] = struct.pack("<H", word)
            else:
                start = 148 + 140 * selector if selector < 2 else 388 + 100 * (selector - 2)
                record = bytearray(self.config_overrides.get(start, bytes(6)))
                offset = 4 if command == 0x38 else 0
                record[offset:offset + 2] = bytes(value)
                self.config_overrides[start] = bytes(record)
            return None if self.write_result == "no-ack" else reply(1)
        if command in (0x34, 0x35):
            self.received_write = True
            if command == 0x34 and self.firmware == "FIR408 V0113P" and 0 <= args[0] < 11:
                if self.write_result != "mismatch":
                    self.config_overrides[FIR_GAIN_ADDRESSES[args[0]]] = bytes(args[1:])
            elif args[0] != 11:
                raise AssertionError("fixture expects an Out8 edit")
            elif self.write_result != "mismatch":
                if command == 0x34:
                    self.out8_raw = int.from_bytes(bytes(args[1:]), "little")
                else:
                    self.out8_muted = bool(args[1])
            return None if self.write_result == "no-ack" else reply(1)
        if command == 0x33 and self.firmware.startswith(("DSP204 V0104", "DSP206 V0104")):
            self.received_write = True
            selector, band, *data = args
            input_channel = selector < 2
            base = 94 + 140 * selector if input_channel else 316 + 100 * (selector - 2)
            small = self.firmware.startswith("DSP204")
            mask_address = (700 if small else 900) + 2 * selector
            mask = int.from_bytes(self.config_overrides.get(mask_address, bytes(2)), "little")
            fault = self.write_result
            if fault != "mismatch":
                self.config_overrides[base + 6 * band] = bytes(data[:6])
                bit = 1 << band
                mask = mask | bit if data[6] else mask & ~bit
                if fault == "compact-peq-mask":
                    mask ^= 0x8000
                self.config_overrides[mask_address] = struct.pack("<H", mask)
            if fault == "compact-peq-global":
                address = 718 if small else 922
                wrong = bytearray(self.config_overrides[address])
                wrong[0] ^= 0x01
                self.config_overrides[address] = bytes(wrong)
            elif fault == "compact-peq-record":
                self.config_overrides[base + 48] = struct.pack("<HHBB", 120, 170, 35, 0)
            elif fault == "compact-peq-link":
                self.config_overrides[394] = struct.pack("<H", 0x100 | 1)
            return None if fault == "no-ack" else reply(1)
        if command == 0x33:
            self.received_write = True
            channel, band, *data = args
            if self.write_result != "mismatch":
                if self.fir:
                    start = 80 + 138 * channel if channel < 4 else 604 + 108 * (channel - 4)
                    mask_address = 1436 + 2 * channel
                else:
                    start = 94 + 140 * channel if channel < 4 else 600 + 104 * (channel - 4)
                    mask_address = 1412 + 2 * channel
                self.config_overrides[start + 6 * band] = bytes(data[:6])
                mask = int.from_bytes(self.config_overrides.get(mask_address, b"\x00\x00"), "little")
                bit = 1 << band
                mask = mask | bit if data[6] else mask & ~bit
                self.config_overrides[mask_address] = mask.to_bytes(2, "little")
            return None if self.write_result == "no-ack" else reply(1)
        if command in (0x30, 0x3D, 0x3E, 0x3F, 0x4B, 0x4C):
            self.received_write = True
            channel, *record = args
            if command == 0x30:
                address = 128 + 138 * channel if self.fir else 654 + 104 * (channel - 4)
            elif command == 0x3D:
                if channel < 4:
                    address = 16 + (138 if self.fir else 140) * channel
                else:
                    address = 568 + 108 * (channel - 4) if self.fir else 576 + 104 * (channel - 4)
            elif command == 0x3E:
                address = 24 + (138 if self.fir else 140) * channel
            elif command == 0x4B:
                address = 596 + 108 * (channel - 4)
            elif command == 0x4C:
                address = 586 + 108 * (channel - 4)
            else:
                address = 658 + 108 * (channel - 4) if self.fir else 664 + 104 * (channel - 4)
            if self.write_result != "mismatch":
                self.config_overrides[address] = bytes(record)
            return None if self.write_result == "no-ack" else reply(1)
        if command in (0x3A, 0x41) and self.firmware.startswith(("DSP204 V0104", "DSP206 V0104")):
            self.received_write = True
            selector, *value = args
            address = 304 + 100 * (selector - 2)
            record = bytearray(self.config_overrides.get(address, bytes(6)))
            if command == 0x3A:
                record[:2] = bytes((value[0], 0))
            else:
                offset = 2 + 2 * value[0]
                record[offset:offset + 2] = bytes(value[1:])
            if self.write_result == "paired-mismatch":
                record[2] ^= 1
            elif self.write_result == "compact-matrix-links":
                owner = bytearray(self.config_overrides[394])
                owner[1] ^= 1
                self.config_overrides[394] = bytes(owner)
            self.config_overrides[address] = bytes(record)
            return reply(1)
        if command in (0x3A, 0x41):
            self.received_write = True
            channel, *data = args
            start = (576 + 108 * (channel - 4)) if self.fir else (584 + 104 * (channel - 4))
            record = bytearray(self.config_overrides.get(start, bytes(10)))
            if self.write_result != "mismatch":
                if command == 0x3A:
                    record[0] = data[0]
                else:
                    offset = 2 + data[0] * 2
                    record[offset:offset + 2] = bytes(data[1:])
            if self.write_result == "paired-mismatch":
                record[2] += 1
            self.config_overrides[start] = bytes(record)
            return None if self.write_result == "no-ack" else reply(1)
        if command in (0x31, 0x32, 0x36, 0x38):
            self.received_write = True
            channel, *value = args
            if command in (0x36, 0x38):
                gain_address = 146 if self.fir else {0: 148, 10: 1296}[channel]
                if self.fir:
                    assert channel == 0
                if self.write_result != "mismatch":
                    self.config_overrides[gain_address + (2 if command == 0x36 else 4)] = (
                        bytes(value) + b"\x00" if command == 0x36 else bytes(value)
                    )
            else:
                if self.fir:
                    start, size = 588 + 108 * (channel - 4), 8
                elif self.firmware in ("DSP204 V0104", "DSP204 V0104P", "DSP206 V0104", "DSP206 V0104P"):
                    start = 142 + 140 * channel if channel < 2 else 310 + 100 * (channel - 2)
                    size = 6
                elif channel < 4:
                    start, size = 142 + 140 * channel, 6
                else:
                    start, size = 594 + 104 * (channel - 4), 6
                record = bytearray(self.config_overrides.get(start, bytes(size)))
                selected = 0 if command == 0x32 else 1
                if self.write_result != "mismatch":
                    record[selected * 2:selected * 2 + 2] = bytes(value[:2])
                    record[4 + selected] = value[2]
                    if self.fir:
                        record[6 + selected] = value[3]
                if self.write_result == "paired-mismatch":
                    if self.fir:
                        record[6 + (1 - selected)] += 1
                    else:
                        record[2 * (1 - selected)] ^= 1
                if self.write_result == "classic-crossover-links":
                    self.config_overrides[678] = struct.pack("<H", 0x81)
                    self.config_overrides[1406] = struct.pack("<H", 0)
                if self.write_result == "fir-crossover-links":
                    self.config_overrides[1322] = struct.pack("<H", 0xC0)
                    self.config_overrides[1430] = struct.pack("<H", 0)
                self.config_overrides[start] = bytes(record)
            return None if self.write_result == "no-ack" else reply(1)
        if command == 0x12:
            if self.received_flash_write and self.write_result == "no-store-completion":
                return None
            return reply(1)
        if command == 0x40:
            meters = bytearray(27 if self.firmware.startswith('4x4') else 42 if self.fir else 38)
            meters[:3] = b"\x12\x3c\x00" if self.fir else b"\x00\x3f\x00"
            for offset, sample in self.meter_overrides.items():
                meters[offset:offset + len(sample)] = sample
            return reply(command, meters)
        raise AssertionError(f"unexpected DSP command {command:#x}")


class LoopbackDsp(socketserver.ThreadingTCPServer):
    daemon_threads = True

    def __init__(self, firmware, ready=True, drop_replies=(), write_result="normal"):
        self.dsp = SimulatedDsp(firmware, drop_replies, write_result)
        self.ready = ready
        self.extra_replies = {}
        self.reply_overrides = {}
        self.reply_gates = {}
        super().__init__(("127.0.0.1", 0), LoopbackHandler)
        self.thread = threading.Thread(target=self.serve_forever, args=(0.05,), daemon=True)
        self.thread.start()

    def __exit__(self, *args):
        self.shutdown()
        self.thread.join()
        super().__exit__(*args)


class LoopbackHandler(socketserver.BaseRequestHandler):
    def handle(self):
        self.request.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        decoder = FrameDecoder()
        if self.server.ready:
            self.request.sendall(encode_frame(reply(0xBE)))
        while chunk := self.request.recv(512):
            for request in decoder.feed(chunk):
                payload = self.server.dsp.respond(request)
                if payload is None:
                    continue
                key = (request[3], tuple(request[4:]))
                response = self.server.reply_overrides.pop(key, encode_frame(payload))
                gate = self.server.reply_gates.pop(key, None)
                if gate is not None and not gate.wait(3):
                    return
                # A fragmented reply must be reassembled before it is accepted.
                self.request.sendall(response[:5])
                extra = self.server.extra_replies.pop(key, b"")
                self.request.sendall(response[5:] + extra)


class SimulatedUsb:
    usb = True

    def __init__(self, firmware):
        self.dsp = SimulatedDsp(firmware)
        self.responses = deque()

    def send(self, data, deadline):
        if data[3] == 0x27:
            # A stale block from another request must not be accepted.
            self.responses.append(reply(0x24, b"\xff" + bytes(50)))
        self.responses.append(self.dsp.respond(data))

    def receive(self, deadline):
        return self.responses.popleft()


class SessionTests(unittest.TestCase):
    def test_lan_startup_and_meter_reads_for_both_firmware_versions(self):
        for firmware, block_count in (("DSP408 V0104", 29), ("FIR408 V0113P", 32)):
            with self.subTest(firmware=firmware), LoopbackDsp(firmware) as peer:
                with TcpLink.open(*peer.server_address) as link:
                    session = DspSession(link)
                    self.assertEqual(session.firmware, firmware)
                    self.assertEqual(session.settings[11].gain_db, -6)
                    self.assertTrue(session.settings[11].muted)
                    self.assertEqual(len(session.read_meters()), 12)
                commands = peer.dsp.requests
                self.assertEqual(commands[:5], [(n, ()) for n in (0x10, 0x13, 0x2C, 0x22, 0x14)])
                self.assertEqual([args for cmd, args in commands if cmd == 0x27],
                                 [(n,) for n in range(block_count)])
                self.assertEqual(len([cmd for cmd, _ in commands if cmd == 0x56]),
                                 12 if block_count == 32 else 0)
                self.assertEqual(commands[-2:], [(0x12, ()), (0x40, ())])
                self.assertTrue({cmd for cmd, _ in commands} <= {0x10, 0x13, 0x2C, 0x22, 0x14, 0x29, 0x56, 0x27, 0x12, 0x40})

    def test_warm_lan_connect_can_start_without_ready_marker(self):
        with LoopbackDsp("DSP408 V0104", ready=False) as peer, TcpLink.open(*peer.server_address) as link:
            session = DspSession(link)
            self.assertEqual(session.firmware, "DSP408 V0104")

    def test_lan_retries_unanswered_startup_reads_on_the_same_socket(self):
        lost = ((0x10, ()), (0x27, (0x1C,)))
        with LoopbackDsp("FIR408 V0113P", drop_replies=lost) as peer, TcpLink.open(*peer.server_address) as link:
            session = DspSession(link)
            self.assertEqual(session.settings[11].gain_db, -6)
            self.assertEqual(peer.dsp.requests.count(lost[0]), 2)
            self.assertEqual(peer.dsp.requests.count(lost[1]), 2)
            self.assertEqual(peer.dsp.requests.count((0x12, ())), 1)

    def test_usb_reads_only_the_required_blocks_and_checks_echoed_index(self):
        for firmware, blocks in (
            ("DSP408 V0104", [2, 3, 5, 8, 11, 13, 14, 15, 16, 17, 18, 19, 20, 21, 22, 23, 24, 25, 26, 27, 28]),
            ("FIR408 V0113P", [2, 3, 5, 8, 11, 13, 14, 15, 16, 17, 18, 19, 20, 22, 24, 26, 27, 28]),
        ):
            with self.subTest(firmware=firmware):
                link = SimulatedUsb(firmware)
                session = DspSession(link)
                self.assertEqual(session.settings[11].gain_db, -6)
                self.assertTrue(session.settings[11].muted)
                self.assertEqual(len(session.read_meters()), 12)
                self.assertEqual(link.dsp.requests[:3], [(n, ()) for n in (0x10, 0x13, 0x2C)])
                self.assertEqual([args[0] for cmd, args in link.dsp.requests if cmd == 0x27], blocks)
                self.assertEqual({cmd for cmd, _ in link.dsp.requests}, {0x10, 0x13, 0x2C, 0x27, 0x40})

    def test_usb_v0104_uses_verified_limiter_settings_on_startup_and_refresh(self):
        link = SimulatedUsb("DSP408 V0104")
        link.dsp.config_overrides[1398] = struct.pack("<H", 220)
        link.dsp.meter_overrides[37] = b"\x80"
        session = DspSession(link)
        meter = session.read_meters()[11]
        self.assertTrue(meter.limiter)
        self.assertFalse(meter.panel_limit)
        link.dsp.config_overrides[1398] = struct.pack("<H", 219)
        session.read_limiters()
        self.assertTrue(session.read_meters()[11].panel_limit)

    def test_v0104p_reads_meters_and_rejects_unsupported_operations(self):
        firmware = "DSP408 V0104P"
        for usb in (False, True):
            with self.subTest(usb=usb), LoopbackDsp(firmware) as peer:
                transport = nullcontext(SimulatedUsb(firmware)) if usb else TcpLink.open(*peer.server_address)
                with transport as link:
                    dsp = link.dsp if usb else peer.dsp
                    dsp.config_overrides = {654: struct.pack("<H", 0x0100), 1398: struct.pack("<H", 220)}
                    dsp.meter_overrides = {0: bytes.fromhex("35 3f 3a 35 3f 3b 35 3f 3c"), 36: b"\x01\x80"}
                    session = DspSession(link)
                    self.assertEqual(session.firmware, firmware)
                    meters = session.read_meters()
                    self.assertEqual([meter.clip for meter in meters[:3]], [False, None, True])
                    self.assertTrue(meters[4].panel_limit)
                    self.assertTrue(meters[11].limiter)
                    self.assertFalse(meters[11].panel_limit)
                    self.assertIsNone(session.settings[0].gain_db)
                    self.assertIsNone(session.active_preset)
                    requests = list(dsp.requests)
                    self.assertEqual(requests, [(0x10, ()), (0x13, ())]
                                     + [(0x27, (block,)) for block in (*range(13, 28, 2), 2, 5, 8, 11, *range(14, 27, 2))]
                                     + [(0x40, ())])
                    blocked = [
                        (session.set_gain, (0, -12)), (session.set_mute, (0, True)),
                        (session.set_delay, (0, 20)), (session.set_polarity, (0, True)),
                        (session.set_channel_name, (0, "A", b"Original")),
                        (session.set_crossover, (0, 0, 1000, 1, session.crossovers[0])),
                        (session.set_gate, (0, None, None)), (session.set_compressor, (4, None, None)),
                        (session.set_limiter, (4, None, None)), (session.set_peq, (0, 0, None, None)),
                        (session.set_route, (4, 1, None)), (session.set_matrix_gain, (4, 0, -12, None)),
                        (session.set_fir_mode, (4, "fir", "iir")), (session.set_fir_generator, (4, None, None)),
                        (session.set_test_tone, (1,)),
                        (session.read_peq, (0,)), (session.read_matrix, ()),
                        (session.read_fir_generators, ()), (session.read_fir_coefficients, (0,)),
                    ]
                    if not usb:
                        blocked += [(session.recall_preset, (None,)), (session.read_presets, ())]
                    for method, args in blocked:
                        with self.subTest(method=method.__name__), self.assertRaisesRegex(DspError, "read_only"):
                            method(*args)
                    with self.assertRaisesRegex(DspError, "invalid_preset_slot" if usb else "read_only"):
                        session.store_preset(None, "Preset", overwrite=False)
                    for command, args in (
                        (0x12, ()), (0x20, (0,)), (0x21, (1,)), (0x26, (0,) * 14),
                        (0x30, (0,) * 11), (0x31, (0,) * 4), (0x32, (0,) * 4),
                        (0x33, (0,) * 9), (0x34, (0,) * 3), (0x35, (0,) * 2),
                        (0x36, (0,) * 2), (0x38, (0,) * 3), (0x39, (0,) * 2),
                        (0x3A, (0,) * 2), (0x3D, (0,) * 9), (0x3E, (0,) * 9),
                        (0x3F, (0,) * 9), (0x41, (0,) * 4), (0x4B, (0,) * 9), (0x4C, (0,) * 2),
                    ):
                        with self.subTest(command=command), self.assertRaisesRegex(DspError, "read_only"):
                            session._query(command, args, compact_edit=True)
                    self.assertEqual(dsp.requests, requests)

    def test_startup_can_be_cancelled_before_a_request(self):
        link = SimulatedUsb("FIR408 V0113P")
        cancelled = threading.Event()
        cancelled.set()
        with self.assertRaises(InterruptedError):
            DspSession(link, cancelled)
        self.assertEqual(link.dsp.requests, [])

    def test_lan_gain_and_mute_require_ack_and_firmware_specific_readback(self):
        for firmware in ("DSP408 V0104", "FIR408 V0113P"):
            with self.subTest(firmware=firmware), LoopbackDsp(firmware) as peer:
                with TcpLink.open(*peer.server_address) as link:
                    session = DspSession(link)
                    self.assertTrue(session.set_gain(11, -19.85))
                    self.assertEqual(session.settings[11].gain_db, -19.8)
                    self.assertEqual(peer.dsp.requests[-2:], [(0x34, (11, 82, 0)), (0x27, (28,))])
                    self.assertTrue(session.set_mute(11, False))
                    self.assertFalse(session.settings[11].muted)
                    self.assertEqual(peer.dsp.requests[-2:], [(0x35, (11, 0)), (0x27, (28,))])
                    self.assertEqual(len(session.read_meters()), 12)

    def test_lan_mismatch_shows_actual_setting_and_keeps_session(self):
        with LoopbackDsp("FIR408 V0113P", write_result="mismatch") as peer:
            with TcpLink.open(*peer.server_address) as link:
                session = DspSession(link)
                self.assertFalse(session.set_gain(11, -12))
                self.assertEqual(session.settings[11].gain_db, -6)
                self.assertEqual(len(session.read_meters()), 12)

    def test_lan_missing_ack_or_readback_requires_reconnect_without_replaying_write(self):
        for behavior, expected_error in (("no-ack", "write_unacknowledged"), ("no-readback", "readback_failed")):
            with self.subTest(behavior=behavior), LoopbackDsp("DSP408 V0104", write_result=behavior) as peer:
                with TcpLink.open(*peer.server_address) as link:
                    session = DspSession(link)
                    with self.assertRaisesRegex(DspError, expected_error):
                        session.set_gain(11, -12)
                    self.assertEqual(session.settings[11].gain_db, -6)
                    self.assertEqual(peer.dsp.requests.count((0x34, (11, 160, 0))), 1)
                    self.assertEqual(peer.dsp.requests.count((0x27, (28,))), 1 if behavior == "no-ack" else 2)
                    with self.assertRaisesRegex(DspError, "reconnect_required"):
                        session.read_meters()

    def test_invalid_gain_and_usb_edits_send_no_write(self):
        usb = SimulatedUsb("FIR408 V0113P")
        session = DspSession(usb)
        with self.assertRaisesRegex(DspError, "read_only"):
            session.set_gain(11, -5)
        with self.assertRaisesRegex(DspError, "read_only"):
            session.set_mute(11, False)
        self.assertFalse(any(command in (0x34, 0x35) for command, _ in usb.dsp.requests))

        with LoopbackDsp("DSP408 V0104") as peer, TcpLink.open(*peer.server_address) as link:
            session = DspSession(link)
            for value in (float("nan"), float("inf"), -60.1, 12.1):
                with self.assertRaisesRegex(DspError, "invalid_gain"):
                    session.set_gain(11, value)
            with self.assertRaisesRegex(DspError, "invalid_channel"):
                session.set_mute(-1, True)
            self.assertFalse(any(command in (0x34, 0x35) for command, _ in peer.dsp.requests))

    def test_buffered_ack_cannot_confirm_the_next_write(self):
        with LoopbackDsp("DSP408 V0104", write_result="no-ack") as peer:
            with TcpLink.open(*peer.server_address) as link:
                session = DspSession(link)
                peer.extra_replies[(0x40, ())] = encode_frame(reply(0x01))
                session.read_meters()
                with self.assertRaisesRegex(DspError, "write_unacknowledged"):
                    session.set_gain(11, -12)
                self.assertEqual(session.settings[11].gain_db, -6)

    def test_buffered_block_after_ack_cannot_replace_the_new_readback(self):
        with LoopbackDsp("DSP408 V0104") as peer, TcpLink.open(*peer.server_address) as link:
            session = DspSession(link)
            stale = bytearray(48)
            stale[0:2] = (220).to_bytes(2, "little")
            stale[10] = 0x80
            peer.extra_replies[(0x34, (11, 160, 0))] = encode_frame(reply(0x24, b"\x1c" + stale))
            self.assertTrue(session.set_gain(11, -12))
            self.assertEqual(session.settings[11].gain_db, -12)

    @patch("dsp408_controller.session.REQUEST_TIMEOUT", 0.06)
    def test_lan_restarts_incomplete_configuration_from_block_zero(self):
        for firmware, block_count in (("DSP408 V0104", 29), ("FIR408 V0113P", 32)):
            with self.subTest(firmware=firmware):
                missing = (0x27, (0x1C,))
                with LoopbackDsp(firmware, drop_replies=(missing, missing)) as peer:
                    with TcpLink.open(*peer.server_address) as link:
                        session = DspSession(link)
                        self.assertEqual(session.settings[11].gain_db, -6)
                    blocks = [args[0] for command, args in peer.dsp.requests if command == 0x27]
                    first_pass = list(range(block_count))
                    first_pass.insert(0x1C, 0x1C)
                    self.assertEqual(blocks, first_pass + list(range(block_count)))
                    self.assertEqual(peer.dsp.requests[-1], (0x12, ()))
                    self.assertEqual(peer.dsp.requests.count((0x12, ())), 1)

    @patch("dsp408_controller.session.STARTUP_READ_TIMEOUT", 0.06)
    def test_lan_moves_to_configuration_after_three_unanswered_metadata_reads(self):
        lost_metadata = ((0x2C, ()), (0x22, ()), (0x14, ()))
        with LoopbackDsp("FIR408 V0113P", drop_replies=lost_metadata * 2) as peer:
            with TcpLink.open(*peer.server_address) as link:
                self.assertEqual(DspSession(link).firmware, "FIR408 V0113P")
            self.assertEqual(peer.dsp.requests[:9], [
                (0x10, ()), (0x13, ()), *(item for item in lost_metadata for _ in range(2)), (0x27, (0,)),
            ])
            self.assertFalse(any(command in (0x29, 0x56) for command, _ in peer.dsp.requests))

    @patch("dsp408_controller.session.REQUEST_TIMEOUT", 0.06)
    def test_lan_gives_up_on_persistent_configuration_loss_without_confirming(self):
        cases = [
            ([(0x27, (28,))] * 6, "configuration_incomplete", 0x1C, 6, 3),
            ([(0x27, (block,)) for block in (1, 2, 3)] * 2, "configuration_unanswered", 3, 2, 1),
        ]
        for lost, reason, last_block, attempts, passes in cases:
            with self.subTest(reason=reason), LoopbackDsp("FIR408 V0113P", drop_replies=lost) as peer:
                with TcpLink.open(*peer.server_address) as link:
                    with self.assertRaisesRegex(DspError, reason):
                        DspSession(link)
                self.assertEqual(peer.dsp.requests.count((0x27, (last_block,))), attempts)
                self.assertEqual(peer.dsp.requests.count((0x27, (0,))), passes)
                self.assertFalse(any(command in (0x12, 0x34, 0x35, 0x40) for command, _ in peer.dsp.requests))
                if reason == "configuration_unanswered":
                    self.assertEqual(peer.dsp.requests[-1], (0x27, (3,)))

    @patch("dsp408_controller.session.REQUEST_TIMEOUT", 0.08)
    def test_lan_corrupt_and_malformed_block_replies_fail_without_a_retry(self):
        corrupt = bytearray(encode_frame(reply(0x24, b"\x02" + bytes(50))))
        corrupt[-1] ^= 1
        cases = [
            (corrupt, "invalid_frame"),
            (encode_frame(reply(0x24)), "invalid_block"),
        ]
        for frame, reason in cases:
            with self.subTest(reason=reason), LoopbackDsp("FIR408 V0113P") as peer:
                peer.reply_overrides[(0x27, (2,))] = frame
                with TcpLink.open(*peer.server_address) as link:
                    with self.assertRaisesRegex(DspError, reason):
                        DspSession(link)
                self.assertEqual(peer.dsp.requests.count((0x27, (2,))), 1)
                self.assertNotIn((0x12, ()), peer.dsp.requests)

    def test_lan_configuration_ignores_block_delivered_before_its_request(self):
        with LoopbackDsp("DSP408 V0104") as peer:
            stale = b"\x1C" + bytes(48)
            peer.extra_replies[(0x27, (0x1B,))] = encode_frame(reply(0x24, stale))
            with TcpLink.open(*peer.server_address) as link:
                self.assertEqual(DspSession(link).settings[11].gain_db, -6)

    @patch("dsp408_controller.session.REQUEST_TIMEOUT", 0.08)
    def test_late_lan_meter_reply_is_retired_before_reading_a_fresh_sample(self):
        request = (0x40, ())
        with LoopbackDsp("DSP408 V0104") as peer, TcpLink.open(*peer.server_address) as link:
            session = DspSession(link)
            gate = threading.Event()
            peer.reply_gates[request] = gate
            # The expired reply says 0 dB; the fresh sample should say -6.02 dB.
            peer.reply_overrides[request] = encode_frame(reply(0x40, b"\x80\x3f\x00" + bytes(35)))
            notices = []

            def delayed():
                notices.append(peer.dsp.requests.count(request))
                gate.set()

            meters = session.read_meters(on_delayed=delayed)
            self.assertEqual(notices, [1])
            self.assertAlmostEqual(meters[0].level_db, -6.0206, places=4)
            self.assertEqual(peer.dsp.requests.count(request), 2)
            self.assertTrue(session.set_gain(11, -12))

    @patch("dsp408_controller.session.METER_GRACE_TIMEOUT", 0.08)
    @patch("dsp408_controller.session.REQUEST_TIMEOUT", 0.08)
    def test_unanswered_meter_is_sent_once_and_prevents_later_edits(self):
        request = (0x40, ())
        with LoopbackDsp("FIR408 V0113P", drop_replies=[request]) as peer:
            with TcpLink.open(*peer.server_address) as link:
                session = DspSession(link)
                notices = []
                with self.assertRaisesRegex(DspError, "response_timeout"):
                    session.read_meters(on_delayed=lambda: notices.append(True))
                self.assertEqual(notices, [True])
                with self.assertRaisesRegex(DspError, "reconnect_required"):
                    session.set_mute(11, False)
                self.assertEqual(peer.dsp.requests.count(request), 1)
                self.assertFalse(any(cmd in (0x34, 0x35) for cmd, _ in peer.dsp.requests))

    @patch("dsp408_controller.session.REQUEST_TIMEOUT", 0.08)
    def test_failed_fresh_meter_read_cannot_run_another_cycle_or_edit(self):
        request = (0x40, ())
        with LoopbackDsp("DSP408 V0104") as peer, TcpLink.open(*peer.server_address) as link:
            session = DspSession(link)
            gate = threading.Event()
            peer.reply_gates[request] = gate

            def delayed():
                peer.dsp.dropped_replies[request] += 1
                gate.set()

            with self.assertRaisesRegex(DspError, "response_timeout"):
                session.read_meters(on_delayed=delayed)
            self.assertEqual(peer.dsp.requests.count(request), 2)
            with self.assertRaisesRegex(DspError, "reconnect_required"):
                session.read_meters(on_delayed=lambda: None)
            self.assertEqual(peer.dsp.requests.count(request), 2)

    @patch("dsp408_controller.session.REQUEST_TIMEOUT", 0.08)
    def test_cancel_while_meter_is_late_does_not_send_a_fresh_read(self):
        request = (0x40, ())
        cancelled = threading.Event()
        with LoopbackDsp("DSP408 V0104", drop_replies=[request]) as peer:
            with TcpLink.open(*peer.server_address) as link:
                session = DspSession(link, cancelled)
                with self.assertRaises(InterruptedError):
                    session.read_meters(on_delayed=cancelled.set)
                self.assertEqual(peer.dsp.requests.count(request), 1)

    @patch("dsp408_controller.session.REQUEST_TIMEOUT", 0.08)
    def test_malformed_late_reply_ends_recovery_without_another_request(self):
        request = (0x40, ())
        with LoopbackDsp("FIR408 V0113P") as peer, TcpLink.open(*peer.server_address) as link:
            session = DspSession(link)
            gate = threading.Event()
            peer.reply_gates[request] = gate
            peer.reply_overrides[request] = encode_frame(reply(0x40, b"\x00"))
            with self.assertRaisesRegex(DspError, "invalid_meter"):
                session.read_meters(on_delayed=gate.set)
            self.assertEqual(peer.dsp.requests.count(request), 1)
            with self.assertRaisesRegex(DspError, "reconnect_required"):
                session.set_gain(11, -9)

    def test_lan_names_arrive_with_existing_configuration_reads(self):
        for firmware, count, center, out8 in (
            ("DSP408 V0104", 29, 296, 1304),
            ("FIR408 V0113P", 32, 292, 1324),
        ):
            with self.subTest(firmware=firmware), LoopbackDsp(firmware) as peer:
                peer.dsp.config_overrides = {center: b"Center\x00 ", out8: b"Sub West"}
                with TcpLink.open(*peer.server_address) as link:
                    session = DspSession(link)
                    self.assertEqual(session.channel_names[2], "Center")
                    self.assertEqual(session.channel_names[11], "Sub West")
                    self.assertIsNone(session.channel_names[10])
                    self.assertEqual(session.settings[11].gain_db, -6)
                    self.assertEqual([args[0] for cmd, args in peer.dsp.requests if cmd == 0x27],
                                     list(range(count)))
                    self.assertTrue(session.set_mute(11, False))
                    self.assertEqual(session.channel_names[11], "Sub West")

    def test_usb_keeps_physical_channel_ids(self):
        link = SimulatedUsb("DSP408 V0104")
        link.dsp.config_overrides = {1304: b"Sub West"}
        session = DspSession(link)
        self.assertEqual(session.channel_names, (None,) * 12)

    def test_lan_active_preset_reuses_the_startup_slot_and_configuration(self):
        for firmware, slot, config_count in (
            ("DSP408 V0104", 20, 29),
            ("FIR408 V0113P", 19, 32),
        ):
            with self.subTest(firmware=firmware), LoopbackDsp(firmware) as peer:
                peer.dsp.active_slot = slot
                peer.dsp.config_overrides = {2: b"Main Floor".ljust(14, b"\x00")}
                with TcpLink.open(*peer.server_address) as link:
                    session = DspSession(link)
                    self.assertEqual(session.active_preset.name, "Main Floor")
                    self.assertEqual(session.active_preset.slot, slot)
                    self.assertEqual(peer.dsp.requests.count((0x14, ())), 1)
                    self.assertEqual([args[0] for cmd, args in peer.dsp.requests if cmd == 0x27],
                                     list(range(config_count)))
                    self.assertTrue(session.set_mute(11, False))
                    self.assertEqual(session.active_preset.name, "Main Floor")
                    self.assertEqual(session.active_preset.slot, slot)

    @patch("dsp408_controller.session.STARTUP_READ_TIMEOUT", 0.06)
    def test_lan_keeps_name_without_valid_slot_and_never_infers_from_directory(self):
        for firmware, invalid in (("DSP408 V0104", 21), ("FIR408 V0113P", 20)):
            with self.subTest(firmware=firmware), LoopbackDsp(firmware) as peer:
                peer.dsp.active_slot = invalid
                peer.dsp.config_overrides = {2: b"Main Floor".ljust(14, b" ")}
                with TcpLink.open(*peer.server_address) as link:
                    current = DspSession(link).active_preset
                    self.assertIsNone(current.slot)
                    self.assertEqual(current.name, "Main Floor")
                    self.assertEqual(peer.dsp.requests.count((0x14, ())), 2)

    def test_factory_zero_is_a_valid_slot_and_usb_uses_no_preset_reads(self):
        with LoopbackDsp("FIR408 V0113P") as peer, TcpLink.open(*peer.server_address) as link:
            preset = DspSession(link).active_preset
            self.assertEqual(preset.slot, 0)
            self.assertIsNone(preset.name)
        usb = SimulatedUsb("FIR408 V0113P")
        self.assertIsNone(DspSession(usb).active_preset)
        self.assertNotIn((0x14, ()), usb.dsp.requests)

    def test_lan_timing_uses_existing_dump_and_survives_a_verified_edit(self):
        for firmware, block_count, input_phase in (
            ("DSP408 V0104", 29, 150),
            ("FIR408 V0113P", 32, 148),
        ):
            with self.subTest(firmware=firmware), LoopbackDsp(firmware) as peer:
                peer.dsp.config_overrides = {input_phase: struct.pack("<HH", 1, 102)}
                with TcpLink.open(*peer.server_address) as link:
                    session = DspSession(link)
                    self.assertEqual(session.settings[0].delay_ms, 1.0625)
                    self.assertTrue(session.settings[0].polarity_inverted)
                    self.assertEqual([args[0] for cmd, args in peer.dsp.requests if cmd == 0x27],
                                     list(range(block_count)))
                    self.assertTrue(session.set_gain(11, -12))
                    self.assertEqual(session.settings[0].delay_ms, 1.0625)
                    self.assertTrue(session.settings[0].polarity_inverted)

    def test_usb_timing_and_crossovers_match_firmware_at_block_boundaries(self):
        for firmware, phase, split_pair, index, other, pair_count in (
            ("DSP408 V0104", 150, 698, 5, b"", 12),
            ("FIR408 V0113P", 148, 1344, 11, b"\x18\x24", 8),
        ):
            with self.subTest(firmware=firmware):
                usb = SimulatedUsb(firmware)
                usb.dsp.config_overrides = {
                    phase: struct.pack("<HH", 1, 96),
                    split_pair: struct.pack("<HHBB", 170, 300, 10, 20) + other,
                }
                session = DspSession(usb)
                self.assertEqual(session.settings[0].delay_ms, 1)
                self.assertTrue(session.settings[0].polarity_inverted)
                self.assertEqual(sum(pair is not None for pair in session.crossovers), pair_count)
                hp, lp = session.crossovers[index]
                self.assertEqual((hp.frequency_hz, hp.mode, hp.q_raw), (1000, 10, 24 if other else None))
                self.assertEqual((lp.frequency_raw, lp.mode, lp.q_raw), (300, 20, 36 if other else None))

    def test_verified_fir_timing_uses_raw_words_at_the_in_a_boundary(self):
        with LoopbackDsp("FIR408 V0113P") as peer, TcpLink.open(*peer.server_address) as link:
            session = DspSession(link)
            self.assertTrue(session.set_delay(0, 0.063))
            self.assertEqual(peer.dsp.requests[-2:], [(0x38, (0, 6, 0)), (0x27, (3,))])
            self.assertEqual(session.settings[0].delay_ms, 0.0625)
            self.assertTrue(session.set_polarity(0, True))
            self.assertEqual(peer.dsp.requests[-2:], [(0x36, (0, 1)), (0x27, (2,))])
            self.assertTrue(session.settings[0].polarity_inverted)

    def test_crossover_reuses_startup_and_preserves_q_across_split_paired_readback(self):
        with LoopbackDsp("FIR408 V0113P") as peer:
            # Other outputs may form groups while the selected Out8 stays independent.
            set_classic_link_bank(peer.dsp, FIR_OUTPUT_LINKS, (3, 0, 4, 8, 16, 32, 64, 128))
            peer.dsp.config_overrides[1344] = struct.pack("<HHBBBB", 100, 214, 0, 13, 24, 36)
            with TcpLink.open(*peer.server_address) as link:
                session = DspSession(link)
                before = session.crossovers[11]
                self.assertEqual([(p.frequency_raw, p.mode, p.q_raw) for p in before],
                                 [(100, 0, 24), (214, 13, 36)])
                self.assertEqual([args[0] for cmd, args in peer.dsp.requests if cmd == 0x27],
                                 list(range(32)))
                start = len(peer.dsp.requests)
                self.assertTrue(session.set_crossover(11, 0, 1000, 10, before))
                reads = [(0x27, (block,)) for block in (26, 27, 13, 15, 17, 19, 22, 24, 28)]
                self.assertEqual(peer.dsp.requests[start:], [*reads, (0x32, (11, 170, 0, 10, 24)), *reads])
                updated = session.crossovers[11]
                self.assertEqual(updated[1], before[1])
                self.assertEqual(updated[0].q_raw, before[0].q_raw)
                self.assertTrue(session.set_crossover(11, 1, 20160, 20, updated))
                self.assertIn((0x31, (11, 44, 1, 20, 36)), peer.dsp.requests)

    def test_stale_crossover_baseline_refreshes_pair_and_never_sends_write(self):
        with LoopbackDsp("FIR408 V0113P") as peer, TcpLink.open(*peer.server_address) as link:
            session = DspSession(link)
            before = session.crossovers[5]
            peer.dsp.config_overrides[696] = struct.pack("<HHBBBB", 0, 0, 0, 0, 0, 22)
            with self.assertRaisesRegex(DspError, "crossover_changed"):
                session.set_crossover(5, 0, 1000, 10, before)
            self.assertFalse(peer.dsp.received_write)
            self.assertEqual(session.crossovers[5][1].q_raw, 22)
            self.assertEqual(peer.dsp.requests[-9:], [
                (0x27, (block,)) for block in (13, 14, 15, 17, 19, 22, 24, 26, 28)
            ])
            self.assertEqual(len(session.read_meters()), 12)

    def test_crossover_rejects_unsupported_selected_q_and_detects_changed_companion(self):
        with LoopbackDsp("FIR408 V0113P", write_result="paired-mismatch") as peer:
            set_unlinked_fir_crossovers(peer.dsp)
            peer.dsp.config_overrides[1344] = struct.pack("<HHBBBB", 100, 214, 0, 13, 37, 36)
            with TcpLink.open(*peer.server_address) as link:
                session = DspSession(link)
                before = session.crossovers[11]
                with self.assertRaisesRegex(DspError, "unknown_setting"):
                    session.set_crossover(11, 0, 1000, 10, before)
                self.assertFalse(peer.dsp.received_write)
                self.assertFalse(session.set_crossover(11, 1, 1000, 10, before))
                self.assertEqual(session.crossovers[11][0].q_raw, 38)

    def test_fir_crossover_without_ack_or_readback_is_never_replayed(self):
        for behavior, error in (("no-ack", "write_unacknowledged"), ("no-readback", "readback_failed")):
            with (self.subTest(behavior=behavior),
                  LoopbackDsp("FIR408 V0113P", write_result=behavior) as peer,
                  TcpLink.open(*peer.server_address) as link,
                  patch("dsp408_controller.session.REQUEST_TIMEOUT", 0.1)):
                set_unlinked_fir_crossovers(peer.dsp)
                session = DspSession(link)
                with self.assertRaisesRegex(DspError, error):
                    session.set_crossover(11, 0, 1000, 10, session.crossovers[11])
                self.assertEqual(peer.dsp.requests.count((0x32, (11, 170, 0, 10, 0))), 1)
                with self.assertRaisesRegex(DspError, "reconnect_required"):
                    session.set_delay(0, 5)

    def test_fir_crossover_rejects_linked_outputs_and_invalid_banks_before_writing(self):
        with LoopbackDsp("FIR408 V0113P") as peer, TcpLink.open(*peer.server_address) as link:
            set_unlinked_fir_crossovers(peer.dsp)
            session = DspSession(link)
            start = len(peer.dsp.requests)
            set_classic_link_bank(peer.dsp, FIR_OUTPUT_LINKS, (3, 0, 4, 8, 16, 32, 64, 128))
            for index in (4, 5):
                with self.subTest(index=index), self.assertRaisesRegex(DspError, "crossover_linked"):
                    session.set_crossover(index, 0, 1000, 10, session.crossovers[index])
            peer.dsp.config_overrides[1430] = struct.pack("<H", 0x180)
            with self.assertRaisesRegex(DspError, "crossover_linked"):
                session.set_crossover(6, 1, 1000, 10, session.crossovers[6])
            self.assertTrue(all(command == 0x27 for command, _ in peer.dsp.requests[start:]))
            self.assertFalse(peer.dsp.received_write)

    def test_fir_crossover_refuses_confirmation_if_a_peer_links_after_ack(self):
        with LoopbackDsp("FIR408 V0113P", write_result="fir-crossover-links") as peer, \
             TcpLink.open(*peer.server_address) as link:
            set_unlinked_fir_crossovers(peer.dsp)
            session = DspSession(link)
            baseline = session.crossovers[5]
            with self.assertRaisesRegex(DspError, "crossover_unverified"):
                session.set_crossover(5, 0, 1000, 10, baseline)
            with self.assertRaisesRegex(DspError, "reconnect_required"):
                session.set_crossover(5, 0, 1000, 10, baseline)
            self.assertEqual(peer.dsp.requests.count((0x32, (5, 170, 0, 10, 0))), 1)

    def test_v0104_crossover_uses_six_byte_record_on_inputs_and_split_outputs(self):
        with LoopbackDsp("DSP408 V0104") as peer:
            set_unlinked_classic_crossovers(peer.dsp)
            with TcpLink.open(*peer.server_address) as link:
                session = DspSession(link)
                self.assertIsNone(session.crossovers[0][0].q_raw)
                for index, selected, hz, mode, wire, block_ids in (
                    (0, 0, 1000, 10, (0x32, (0, 170, 0, 10)), (2, 3, 5, 8, 11)),
                    (5, 1, 20160, 20, (0x31, (5, 44, 1, 20)), (13, 14, 15, 17, 19, 21, 23, 26, 28)),
                ):
                    with self.subTest(index=index):
                        start = len(peer.dsp.requests)
                        reads = [(0x27, (block,)) for block in block_ids]
                        before = session.crossovers[index]
                        self.assertTrue(session.set_crossover(index, selected, hz, mode, before))
                        self.assertEqual(peer.dsp.requests[start:], [*reads, wire, *reads])
                        self.assertEqual(session.crossovers[index][1 - selected], before[1 - selected])

    def test_v0104_crossover_rejects_linked_and_invalid_bank_before_writing(self):
        with LoopbackDsp("DSP408 V0104") as peer:
            set_unlinked_classic_crossovers(peer.dsp)
            with TcpLink.open(*peer.server_address) as link:
                session = DspSession(link)
                set_classic_link_bank(peer.dsp, CLASSIC_INPUT_LINKS, (3, 0, 4, 8))
                set_classic_link_bank(peer.dsp, CLASSIC_OUTPUT_LINKS, (3, 0, 4, 8, 16, 32, 64, 128))
                for index in (0, 1, 4, 5):
                    for selected in (0, 1):
                        with self.subTest(index=index, selected=selected):
                            with self.assertRaisesRegex(DspError, "crossover_linked"):
                                session.set_crossover(index, selected, 1000, 10, session.crossovers[index])
                peer.dsp.config_overrides[1406] = struct.pack("<H", 0x0180)
                with self.assertRaisesRegex(DspError, "crossover_linked"):
                    session.set_crossover(6, 0, 1000, 10, session.crossovers[6])
                self.assertFalse(peer.dsp.received_write)
                self.assertTrue(session.set_crossover(2, 0, 1000, 10, session.crossovers[2]))

    def test_v0104_stale_crossover_refreshes_pair_without_writing(self):
        with LoopbackDsp("DSP408 V0104") as peer:
            set_unlinked_classic_crossovers(peer.dsp)
            with TcpLink.open(*peer.server_address) as link:
                session = DspSession(link)
                baseline = session.crossovers[5]
                peer.dsp.config_overrides[698] = struct.pack("<HHBB", 0, 170, 0, 10)
                with self.assertRaisesRegex(DspError, "crossover_changed"):
                    session.set_crossover(5, 0, 1000, 10, baseline)
                self.assertFalse(peer.dsp.received_write)
                self.assertEqual(session.crossovers[5][1].frequency_raw, 170)
                self.assertEqual(len(session.read_meters()), 12)

    def test_v0104_crossover_verifies_full_bank_and_pair_without_retrying(self):
        for behavior in ("mismatch", "paired-mismatch", "classic-crossover-links"):
            with self.subTest(behavior=behavior), LoopbackDsp("DSP408 V0104", write_result=behavior) as peer:
                set_unlinked_classic_crossovers(peer.dsp)
                with TcpLink.open(*peer.server_address) as link:
                    session = DspSession(link)
                    with self.assertRaisesRegex(DspError, "crossover_unverified"):
                        session.set_crossover(5, 1, 1000, 10, session.crossovers[5])
                    with self.assertRaisesRegex(DspError, "reconnect_required"):
                        session.set_crossover(5, 1, 1000, 10, session.crossovers[5])
                    self.assertEqual([req for req in peer.dsp.requests if req[0] in (0x31, 0x32)],
                                     [(0x31, (5, 170, 0, 10))])

    def test_v0104_timing_truncates_and_reads_next_block_at_boundary(self):
        with LoopbackDsp("DSP408 V0104") as peer, TcpLink.open(*peer.server_address) as link:
            session = DspSession(link)
            self.assertTrue(session.set_delay(10, 0.020))
            self.assertEqual(peer.dsp.requests[-2:], [(0x38, (10, 1, 0)), (0x27, (26,))])
            self.assertEqual(session.settings[10].delay_ms, 1 / 96)
            self.assertTrue(session.set_polarity(0, True))
            self.assertEqual(peer.dsp.requests[-2:], [(0x36, (0, 1)), (0x27, (3,))])

    def test_v0104_polarity_write_needs_exact_word_even_when_old_state_was_inverted(self):
        with LoopbackDsp("DSP408 V0104", write_result="mismatch") as peer:
            peer.dsp.config_overrides[150] = struct.pack("<H", 0x8000)
            with TcpLink.open(*peer.server_address) as link:
                session = DspSession(link)
                self.assertFalse(session.set_polarity(0, True))
                self.assertTrue(session.settings[0].polarity_inverted)

    def test_usb_cannot_write_timing_or_crossover_and_fir_crossover_needs_output(self):
        with LoopbackDsp("FIR408 V0113P") as peer, TcpLink.open(*peer.server_address) as link:
            session = DspSession(link)
            self.assertIsNone(session.crossovers[0])
            with self.assertRaisesRegex(DspError, "invalid_channel"):
                session.set_crossover(0, 0, 1000, 10, None)
            self.assertFalse(peer.dsp.received_write)
        for firmware in ("FIR408 V0113P", "DSP408 V0104"):
            link = SimulatedUsb(firmware)
            session = DspSession(link)
            baseline = session.crossovers[11]
            self.assertIsNotNone(baseline)
            for control, args in ((session.set_delay, (0, 22)), (session.set_polarity, (0, True)),
                                  (session.set_crossover, (11, 0, 1000, 10, baseline))):
                with self.assertRaisesRegex(DspError, "read_only"):
                    control(*args)
            self.assertFalse(link.dsp.received_write)
