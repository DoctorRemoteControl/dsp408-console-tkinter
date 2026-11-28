"""DSP startup, metering and verified LAN control."""

from collections.abc import Callable
from dataclasses import replace
from threading import Event
from time import monotonic
from typing import Literal

from .compressors import (
    CompressorState, CompressorValues, compressor_blocks, compressor_indices, decode_compressor, encode_compressor,
)
from .equalizer import PeqBand, PeqValues, decode_peq_band, encode_peq_band, peq_band_count, peq_blocks
from .fir_coefficients import FIRST_TAP, coefficient_windows, decode_coefficient_window
from .fir_generator import (
    GENERATOR_OUTPUTS, FirGeneratorState, FirGeneratorValues, decode_generator, encode_generator, generator_blocks,
)
from .gates import GateState, GateValues, decode_gate, encode_gate, gate_blocks
from .links import Link, TcpLink, remaining
from .limiters import LimiterState, LimiterValues, decode_limiter, encode_limiter, limiter_blocks
from .presets import FACTORY_PRESET, PresetDirectory, PresetSlot, encode_preset_name, slot_count
from .protocol import (
    ACTIVE_PRESET_NAME_OFFSET, BLOCK_SIZE, CHANNEL_NAME_SIZE, CHANNELS, CLASSIC_FIRMWARE,
    CLASSIC_PROFILE, COMPACT_METER_LAYOUTS, CROSSOVER_MODES, DELAY_OFFSET, FIR_FIRMWARE,
    FIR_MODES, FIRST_OUTPUT, MINI_FIRMWARE, MINI_LAST_BLOCK, MINI_METER_BLOCKS, MUTE_BLOCK, POLARITY_OFFSET, PRESET_NAME_SIZE, PROFILES,
    ActivePreset, CrossoverPair, DspError, FirMode, Meter, Settings,
    _read_field, classic_meter_blocks, crossover_frequency_word, crossover_location, decode_active_preset_name,
    decode_crossover, decode_fir_mode, decode_label, decode_meters, decode_mini_meters, decode_settings,
    delay_word, encode_channel_name, fir_mode_address, gain_from_word, gain_word, identify, is_meter_only_firmware, is_reply,
    read_channel_name_records, read_word, required_blocks,
)
from .routing import MAX_MASK, MatrixRow, decode_matrix_row, matrix_blocks, matrix_gain_word

FIR_WINDOWS = (0, 157, 315, 472, 630, 708, 787, 866, 945, 1024, 1102, 1181)
LAN_STARTUP_READS = (0x10, 0x13, 0x2C, 0x22, 0x14, 0x29, 0x56, 0x27)
REQUEST_TIMEOUT = 1.2
METER_GRACE_TIMEOUT = 1.2
STARTUP_READ_TIMEOUT = 0.5
PRESET_ACK_TIMEOUT = 10.0
FIR_EXPORT_TIMEOUT = 10.0
MAX_CONFIGURATION_PASSES = 3
MAX_CONSECUTIVE_MISSES = 3


class DspSession:
    def __init__(self, link: Link, cancelled: Event | None = None):
        self.link = link
        self.cancelled = cancelled
        self._needs_reconnect = False
        self.firmware = ""
        self.mini_input_flags: tuple[bool | None, bool | None] | None = None
        self._needs_meter_after_preset = False
        if not link.usb:
            self._wait_for_ready()
        self._query(0x10, matches=lambda data: len(data) == 5)
        self.firmware = identify(self._query(0x13)[4:])
        self.active_preset: ActivePreset | None = None
        if self.meter_only:
            mini = self.firmware in MINI_FIRMWARE
            if mini and not link.usb:
                raise DspError("mini_usb_only")
            meter_blocks = MINI_METER_BLOCKS if mini else classic_meter_blocks(self.firmware)
            self._blocks = self._read_blocks(meter_blocks)
            self.channel_name_records = (None,) * len(CHANNELS)
            self.settings = (Settings(None, None),) * len(CHANNELS)
            self.fir_modes = (None,) * len(CHANNELS)
            return
        fir = self.firmware == FIR_FIRMWARE
        system_info = self._query(0x2C, matches=lambda data: len(data) == (11 if fir else 10), optional=True)
        if link.usb:
            self._blocks = {block: self._read_block(block) for block in required_blocks(self.firmware)}
            self.channel_name_records = (None,) * len(CHANNELS)
        else:
            active_slot = self._read_lan_startup(fir, consecutive_misses=0 if system_info else 1)
            self._blocks = self._read_lan_configuration()
            self._discard_tcp_replies()
            self._query(0x12, reply_command=0x01, matches=lambda data: len(data) == 4)
            self.channel_name_records = read_channel_name_records(self.firmware, self._blocks)
            preset_name = decode_active_preset_name(self._blocks)
            if active_slot is not None or preset_name is not None:
                self.active_preset = ActivePreset(slot=active_slot, name=preset_name)
        self.settings = decode_settings(self.firmware, self._blocks, include_timing=True)
        self.fir_modes = self._decode_fir_modes()

    @property
    def meter_only(self) -> bool:
        return is_meter_only_firmware(self.firmware)

    def _decode_fir_modes(self) -> tuple[FirMode | None, ...]:
        return tuple(decode_fir_mode(fir_mode_address(self.firmware, index), self._blocks)
                     for index in range(len(CHANNELS)))

    @property
    def channel_names(self) -> tuple[str | None, ...]:
        return tuple(decode_label(record) if record is not None else None for record in self.channel_name_records)

    @property
    def crossovers(self) -> tuple[CrossoverPair | None, ...]:
        if self.meter_only:
            return (None,) * len(CHANNELS)
        return tuple(
            decode_crossover(location, self._blocks) if (location := crossover_location(self.firmware, index)) else None
            for index in range(len(CHANNELS))
        )

    def _discard_tcp_replies(self) -> None:
        if isinstance(self.link, TcpLink):
            self.link.discard_pending()

    def _read_block(self, block: int, *, retry: bool = False) -> bytes:
        if self.firmware in MINI_FIRMWARE:
            size = 30 if block == MINI_LAST_BLOCK else BLOCK_SIZE
        else:
            profile = COMPACT_METER_LAYOUTS.get(self.firmware)
            if profile is None:
                profile = CLASSIC_PROFILE if self.meter_only else PROFILES[self.firmware]
            size = profile.last_block_size if block == profile.block_count - 1 else BLOCK_SIZE
        data = self._query(0x27, (block,), reply_command=0x24,
                           matches=lambda reply: len(reply) < 5 or reply[4] == block, retry=retry)
        if len(data) != size + 5:
            raise DspError("invalid_block", f"0x{block:02X}")
        return data[5:]

    def _wait_for_ready(self) -> None:
        deadline = monotonic() + 0.5
        try:
            while True:
                self._check_cancelled()
                if self.link.receive(deadline) == b"\x01\x00\x01\xbe":
                    return
        except TimeoutError:
            # A warm TCP reconnect can omit the unsolicited ready frame.
            pass

    def _check_cancelled(self) -> None:
        if self.cancelled is not None and self.cancelled.is_set():
            raise InterruptedError

    def _query(
        self, command: int, args: tuple[int, ...] = (), *,
        reply_command: int | None = None, matches: Callable[[bytes], bool] | None = None,
        optional: bool = False, retry: bool = True,
        timeout: float | None = None,
        on_delayed: Callable[[], None] | None = None,
    ) -> bytes:
        if self._needs_reconnect:
            raise DspError("reconnect_required")
        if self.meter_only and command not in (0x27, 0x40):
            raise DspError("read_only")
        expected = command if reply_command is None else reply_command
        attempts = 2 if retry and not self.link.usb and command in LAN_STARTUP_READS else 1
        payload = bytes((0, 1, len(args) + 1, command, *args))
        for attempt in range(attempts):
            self._check_cancelled()
            window = STARTUP_READ_TIMEOUT if optional else REQUEST_TIMEOUT
            deadline = monotonic() + (window if timeout is None else timeout)
            try:
                self.link.send(payload, deadline)
            except TimeoutError as exc:
                # A send timeout can leave part of a TCP frame on the wire.
                raise DspError("send_timeout", f"0x{command:02X}") from exc
            try:
                return self._receive_reply(expected, matches, deadline)
            except TimeoutError as exc:
                if on_delayed is not None:
                    self._check_cancelled()
                    on_delayed()
                    try:
                        return self._receive_reply(expected, matches, deadline + METER_GRACE_TIMEOUT)
                    except TimeoutError as grace_expired:
                        raise DspError("response_timeout", f"0x{command:02X}") from grace_expired
                if attempt == attempts - 1 and not optional:
                    raise DspError("response_timeout", f"0x{command:02X}") from exc
        return b""

    def _receive_reply(
        self, command: int, matches: Callable[[bytes], bool] | None, deadline: float,
    ) -> bytes:
        while True:
            self._check_cancelled()
            reply = self.link.receive(deadline)
            if is_reply(reply, command) and (matches is None or matches(reply)):
                return reply

    def _read_lan_startup(self, fir: bool, consecutive_misses: int) -> int | None:
        active_slot = None

        def read_metadata(command: int, args: tuple[int, ...] = (), *, matches: Callable[[bytes], bool]) -> bool:
            nonlocal consecutive_misses, active_slot
            reply = self._query(command, args, matches=matches, optional=True)
            if command == 0x14 and reply:
                active_slot = reply[4]
            consecutive_misses = 0 if reply else consecutive_misses + 1
            return consecutive_misses < MAX_CONSECUTIVE_MISSES

        preset_count = 19 if fir else 20
        if not read_metadata(0x22, matches=lambda d: len(d) == (23 if fir else 24)):
            return active_slot
        if not read_metadata(0x14, matches=lambda d: len(d) == 5 and d[4] <= preset_count):
            return active_slot
        for index in range(preset_count):
            if not read_metadata(0x29, (index,), matches=lambda d: len(d) == 19 and d[4] == index):
                return active_slot
        if fir:
            for window in FIR_WINDOWS:
                low = window & 0xFF
                high = window >> 8
                echo = bytes((0, high, low))
                if not read_metadata(0x56, (0, low, high), matches=lambda d: len(d) == 59 and d[4:7] == echo):
                    return active_slot
        return active_slot

    def _read_lan_configuration(self) -> dict[int, bytes]:
        profile = PROFILES[self.firmware]
        for _ in range(MAX_CONFIGURATION_PASSES):
            blocks = {}
            complete = True
            consecutive_misses = 0
            for block in range(profile.block_count):
                self._check_cancelled()
                self._discard_tcp_replies()
                try:
                    data = self._read_block(block, retry=True)
                except DspError as exc:
                    if exc.code != "response_timeout":
                        raise
                    complete = False
                    consecutive_misses += 1
                    if consecutive_misses >= MAX_CONSECUTIVE_MISSES:
                        raise DspError("configuration_unanswered", f"0x{block:02X}") from exc
                    continue
                consecutive_misses = 0
                blocks[block] = data
            if complete:
                return blocks
        raise DspError("configuration_incomplete")

    def read_meters(self, *, on_delayed: Callable[[], None] | None = None) -> tuple[Meter, ...]:
        if self.link.usb or on_delayed is None:
            payload = self._query(0x40)
            if self.firmware in MINI_FIRMWARE:
                meters, self.mini_input_flags = decode_mini_meters(payload, self._blocks)
            else:
                meters = decode_meters(self.firmware, payload, self._blocks)
            self._needs_meter_after_preset = False
            return meters

        delayed = False

        def report_delay() -> None:
            nonlocal delayed
            delayed = True
            on_delayed()

        try:
            self._check_cancelled()
            self._discard_tcp_replies()
            meters = decode_meters(self.firmware, self._query(0x40, on_delayed=report_delay), self._blocks)
            if delayed:
                # Retire the expired reply before requesting and publishing a fresh sample.
                self._check_cancelled()
                self._discard_tcp_replies()
                meters = decode_meters(self.firmware, self._query(0x40), self._blocks)
            self._needs_meter_after_preset = False
            return meters
        except InterruptedError:
            raise
        except (DspError, OSError):
            self._needs_reconnect = True
            raise

    def _check_channel(self, index: int, *, editing: bool = False) -> None:
        if self._needs_reconnect:
            raise DspError("reconnect_required")
        if self.meter_only or (editing and self.link.usb):
            raise DspError("read_only")
        if editing and self._needs_meter_after_preset:
            raise DspError("preset_waiting_for_meter")
        if type(index) is not int or not 0 <= index < len(CHANNELS):
            raise DspError("invalid_channel")

    def set_gain(self, index: int, value: float) -> bool:
        self._check_channel(index, editing=True)
        raw = gain_word(value)
        block = PROFILES[self.firmware].gain_addresses[index] // BLOCK_SIZE
        return self._apply(index, 0x34, tuple(raw.to_bytes(2, "little")), block, "gain_db", gain_from_word(raw))

    def set_mute(self, index: int, muted: bool) -> bool:
        self._check_channel(index, editing=True)
        if type(muted) is not bool:
            raise DspError("invalid_mute")
        return self._apply(index, 0x35, (int(muted),), MUTE_BLOCK, "muted", muted)

    def set_delay(self, index: int, ms: float) -> bool:
        self._check_channel(index, editing=True)
        raw = delay_word(ms)
        return self._write_timing(index, 0x38, "delay_ms", DELAY_OFFSET, raw, 2)

    def set_channel_name(
        self, index: int, name: str, baseline: bytes,
    ) -> Literal["verified", "stale", "mismatch"]:
        self._check_channel(index, editing=True)
        if not isinstance(baseline, bytes) or len(baseline) != CHANNEL_NAME_SIZE:
            raise DspError("unknown_setting", CHANNELS[index])
        target = encode_channel_name(name)
        address = PROFILES[self.firmware].name_addresses[index]
        blocks = range(address // BLOCK_SIZE, (address + CHANNEL_NAME_SIZE - 1) // BLOCK_SIZE + 1)
        try:
            before = _read_field(address, CHANNEL_NAME_SIZE, self._read_blocks(blocks))
        except InterruptedError:
            raise
        except (DspError, OSError) as exc:
            self._needs_reconnect = True
            raise DspError("reconnect_required", CHANNELS[index]) from exc

        status: Literal["verified", "stale", "mismatch"] = "stale"
        actual = before
        if before == baseline:
            self._write_and_refresh(index, 0x3D, tuple(target), blocks)
            actual = _read_field(address, CHANNEL_NAME_SIZE, self._blocks)
            status = "verified" if actual == target else "mismatch"
        self.channel_name_records = (*self.channel_name_records[:index], actual, *self.channel_name_records[index + 1:])
        return status

    def set_polarity(self, index: int, inverted: bool) -> bool:
        self._check_channel(index, editing=True)
        if type(inverted) is not bool:
            raise DspError("invalid_polarity")
        return self._write_timing(index, 0x36, "polarity_inverted", POLARITY_OFFSET, int(inverted), 1)

    def set_fir_mode(
        self, index: int, mode: FirMode, expected_mode: FirMode,
    ) -> Literal["verified", "stale", "mismatch"]:
        self._check_channel(index, editing=True)
        address = fir_mode_address(self.firmware, index)
        if address is None:
            raise DspError("fir_mode_unavailable", CHANNELS[index])
        if mode not in FIR_MODES or expected_mode not in FIR_MODES:
            raise DspError("invalid_fir_mode")
        blocks = (address // BLOCK_SIZE,)
        try:
            before = decode_fir_mode(address, self._read_blocks(blocks))
        except InterruptedError:
            raise
        except (DspError, OSError) as exc:
            self._needs_reconnect = True
            raise DspError("reconnect_required", CHANNELS[index]) from exc

        status: Literal["verified", "stale", "mismatch"] = "stale"
        actual = before
        if before == expected_mode:
            self._write_and_refresh(index, 0x4C, (FIR_MODES.index(mode),), blocks)
            actual = decode_fir_mode(address, self._blocks)
            status = "verified" if actual == mode else "mismatch"
        self.fir_modes = (*self.fir_modes[:index], actual, *self.fir_modes[index + 1:])
        return status

    def _write_timing(self, index: int, command: int, field: str, offset: int, raw: int, width: int) -> bool:
        if getattr(self.settings[index], field) is None:
            raise DspError("unknown_setting", CHANNELS[index])
        address = PROFILES[self.firmware].gain_addresses[index] + offset
        self._write_and_refresh(index, command, tuple(raw.to_bytes(width, "little")), (address // BLOCK_SIZE,))
        return read_word(address, self._blocks) == raw

    def set_crossover(self, index: int, selected_pass: int, hz: float, mode: int, baseline: CrossoverPair) -> bool:
        self._check_channel(index, editing=True)
        location = crossover_location(self.firmware, index)
        if location is None:
            raise DspError("invalid_channel")
        if type(selected_pass) is not int or selected_pass not in (0, 1):
            raise DspError("invalid_crossover_pass")
        if type(mode) is not int or not 0 <= mode < len(CROSSOVER_MODES):
            raise DspError("invalid_crossover_mode")
        frequency = crossover_frequency_word(hz)
        address, size = location
        blocks = range(address // BLOCK_SIZE, (address + size - 1) // BLOCK_SIZE + 1)
        try:
            self._refresh_blocks(blocks)
        except InterruptedError:
            raise
        except (DspError, OSError) as exc:
            self._needs_reconnect = True
            raise DspError("reconnect_required", CHANNELS[index]) from exc

        before = decode_crossover(location, self._blocks)
        if before != baseline:
            raise DspError("crossover_changed", CHANNELS[index])
        if before is None or not before[selected_pass].writable:
            raise DspError("unknown_setting", CHANNELS[index])
        updated = replace(before[selected_pass], frequency_raw=frequency, mode=mode)
        expected = (updated, before[1]) if selected_pass == 0 else (before[0], updated)
        command = 0x32 if selected_pass == 0 else 0x31
        args = (*frequency.to_bytes(2, "little"), mode)
        if updated.q_raw is not None:
            args += (updated.q_raw,)
        self._write_and_refresh(index, command, args, blocks)
        return decode_crossover(location, self._blocks) == expected

    def read_peq(self, index: int) -> tuple[PeqBand | None, ...]:
        self._check_channel(index)
        blocks = self._read_blocks(peq_blocks(self.firmware, index))
        return tuple(decode_peq_band(self.firmware, index, band, blocks) for band in range(peq_band_count(index)))

    def read_matrix(self) -> tuple[MatrixRow | None, ...]:
        self._check_channel(FIRST_OUTPUT)
        blocks = self._read_blocks(matrix_blocks(self.firmware))
        return tuple(decode_matrix_row(self.firmware, output, blocks)
                     for output in range(FIRST_OUTPUT, len(CHANNELS)))

    def read_gates(self) -> tuple[GateState | None, ...]:
        self._check_channel(0)
        blocks = self._read_blocks(gate_blocks(self.firmware))
        return tuple(decode_gate(self.firmware, index, blocks) for index in range(FIRST_OUTPUT))

    def set_gate(
        self, index: int, values: GateValues, baseline: GateState,
    ) -> tuple[Literal["verified", "stale", "mismatch"], GateState | None]:
        self._check_channel(index, editing=True)
        if index >= FIRST_OUTPUT:
            raise DspError("invalid_gate_input")
        if not isinstance(baseline, GateState):
            raise DspError("unknown_setting", CHANNELS[index])
        target = encode_gate(values)
        blocks = gate_blocks(self.firmware, index)
        try:
            before = decode_gate(self.firmware, index, self._read_blocks(blocks))
        except InterruptedError:
            raise
        except (DspError, OSError) as exc:
            self._needs_reconnect = True
            raise DspError("reconnect_required", CHANNELS[index]) from exc
        if before != baseline:
            return "stale", before
        self._write_and_refresh(index, 0x3E, target.write_args(), blocks)
        actual = decode_gate(self.firmware, index, self._blocks)
        return ("verified" if actual == target else "mismatch"), actual

    def read_compressors(self) -> tuple[CompressorState | None, ...]:
        indices = compressor_indices(self.firmware)
        self._check_channel(indices.start)
        blocks = self._read_dynamics_blocks(compressor_blocks(self.firmware))
        return tuple(decode_compressor(self.firmware, index, blocks) for index in indices)

    def set_compressor(
        self, index: int, values: CompressorValues, baseline: CompressorState,
    ) -> tuple[Literal["verified", "stale", "mismatch"], CompressorState | None]:
        self._check_channel(index, editing=True)
        if index not in compressor_indices(self.firmware):
            raise DspError("invalid_compressor_channel")
        if not isinstance(baseline, CompressorState) or not baseline.writable:
            raise DspError("unknown_setting", CHANNELS[index])
        target = encode_compressor(self.firmware, values, baseline)
        blocks = compressor_blocks(self.firmware, index)
        try:
            before = decode_compressor(self.firmware, index, self._read_dynamics_blocks(blocks))
        except InterruptedError:
            raise
        except (DspError, OSError) as exc:
            self._needs_reconnect = True
            raise DspError("reconnect_required", CHANNELS[index]) from exc
        if before != baseline:
            return "stale", before
        self._write_and_refresh(index, 0x30, target.write_args(), blocks)
        actual = decode_compressor(self.firmware, index, self._blocks)
        return ("verified" if actual == target else "mismatch"), actual

    def read_fir_coefficients(self, index: int) -> tuple[float, ...]:
        self._check_channel(index)
        if self.link.usb:
            raise DspError("fir_export_requires_lan")
        if self.firmware != FIR_FIRMWARE or index not in FIRST_TAP:
            raise DspError("fir_export_unsupported")
        if self._needs_meter_after_preset:
            raise DspError("preset_waiting_for_meter")

        deadline = monotonic() + FIR_EXPORT_TIMEOUT
        values: list[float] = []
        try:
            self._discard_tcp_replies()
            for number, slot, count in coefficient_windows(index):
                low, high = number & 0xFF, number >> 8
                echo = bytes((0, high, low))
                reply = self._query(0x56, (0, low, high), matches=lambda data: data[4:7] == echo, retry=False,
                                    timeout=min(REQUEST_TIMEOUT, remaining(deadline)))
                values.extend(decode_coefficient_window(
                    reply[7:], slot, count, first=not values, padded=index == 0 and count < 13,
                ))
        except InterruptedError:
            raise
        except (DspError, OSError) as exc:
            if isinstance(exc, DspError) and exc.code in ("fir_coefficients_unavailable", "fir_coefficients_incomplete"):
                raise
            self._needs_reconnect = True
            raise DspError("fir_coefficients_read_failed", CHANNELS[index]) from exc
        return tuple(values)

    def read_fir_generators(self) -> tuple[FirGeneratorState | None, ...]:
        self._check_channel(FIRST_OUTPUT)
        if self.firmware != FIR_FIRMWARE:
            raise DspError("fir_generator_unavailable")
        blocks = self._read_blocks(generator_blocks())
        return tuple(decode_generator(index, blocks) for index in range(FIRST_OUTPUT, len(CHANNELS)))

    def set_fir_generator(
        self, index: int, values: FirGeneratorValues, baseline: FirGeneratorState,
    ) -> tuple[Literal["verified", "stale", "mismatch"], FirGeneratorState | None]:
        self._check_channel(index, editing=True)
        if self.firmware != FIR_FIRMWARE:
            raise DspError("fir_generator_unavailable")
        if index not in GENERATOR_OUTPUTS:
            raise DspError("fir_generator_read_only", CHANNELS[index])
        if not isinstance(baseline, FirGeneratorState) or not baseline.editable:
            raise DspError("unknown_setting", CHANNELS[index])
        target = encode_generator(values, baseline)
        blocks = generator_blocks(index)
        try:
            before = decode_generator(index, self._read_blocks(blocks))
        except InterruptedError:
            raise
        except (DspError, OSError) as exc:
            self._needs_reconnect = True
            raise DspError("reconnect_required", CHANNELS[index]) from exc
        if before != baseline:
            return "stale", before
        self._write_and_refresh(index, 0x4B, tuple(target.record), blocks)
        actual = decode_generator(index, self._blocks)
        return ("verified" if actual == target else "mismatch"), actual

    def read_limiters(self) -> tuple[LimiterState | None, ...]:
        self._check_channel(FIRST_OUTPUT)
        blocks = self._read_dynamics_blocks(limiter_blocks(self.firmware))
        return tuple(decode_limiter(self.firmware, index, blocks) for index in range(FIRST_OUTPUT, len(CHANNELS)))

    def set_limiter(
        self, index: int, values: LimiterValues, baseline: LimiterState,
    ) -> tuple[Literal["verified", "stale", "mismatch"], LimiterState | None]:
        self._check_channel(index, editing=True)
        if index < FIRST_OUTPUT:
            raise DspError("invalid_limiter_output")
        if not isinstance(baseline, LimiterState) or not baseline.writable:
            raise DspError("unknown_setting", CHANNELS[index])
        target = encode_limiter(self.firmware, values)
        blocks = limiter_blocks(self.firmware, index)
        try:
            before = decode_limiter(self.firmware, index, self._read_dynamics_blocks(blocks))
        except InterruptedError:
            raise
        except (DspError, OSError) as exc:
            self._needs_reconnect = True
            raise DspError("reconnect_required", CHANNELS[index]) from exc
        if before != baseline:
            return "stale", before
        self._write_and_refresh(index, 0x3F, target.write_args(), blocks)
        actual = decode_limiter(self.firmware, index, self._blocks)
        return ("verified" if actual == target else "mismatch"), actual

    def _read_preset_flags(self) -> bytes:
        self._discard_tcp_replies()
        count = slot_count(self.firmware)
        return self._query(0x22, matches=lambda reply: len(reply) == 4 + count, retry=False)[4:]

    def _read_preset_slot(self, number: int, flags: bytes) -> PresetSlot:
        self._discard_tcp_replies()
        index = number - 1
        reply = self._query(0x29, (index,),
                            matches=lambda data: len(data) == 5 + PRESET_NAME_SIZE and data[4] == index,
                            retry=False)
        return PresetSlot(number, flags[index] == 0xFF, reply[5:])

    def _read_active_slot(self) -> int:
        self._discard_tcp_replies()
        count = slot_count(self.firmware)
        return self._query(0x14, matches=lambda data: len(data) == 5 and data[4] <= count, retry=False)[4]

    def read_presets(self) -> PresetDirectory:
        self._check_channel(0)
        if self.link.usb:
            raise DspError("read_only")
        try:
            flags = self._read_preset_flags()
            slots = tuple(self._read_preset_slot(index + 1, flags) for index in range(len(flags)))
            active = self._read_active_slot()
            name = decode_active_preset_name(self._read_blocks((0,)))
        except InterruptedError:
            raise
        except (DspError, OSError):
            self._needs_reconnect = True
            raise
        return PresetDirectory(ActivePreset(active, name), (FACTORY_PRESET, *slots))

    def _check_preset_operation(self, baseline: PresetSlot, minimum: int) -> None:
        self._check_channel(0, editing=True)
        if (not isinstance(baseline, PresetSlot) or type(baseline.number) is not int
                or not minimum <= baseline.number <= slot_count(self.firmware)):
            raise DspError("invalid_preset_slot")

    def _read_store_target(self, number: int) -> PresetSlot:
        return self._read_preset_slot(number, self._read_preset_flags())

    def _preflight_preset(self, number: int) -> PresetSlot:
        if number == 0:
            return FACTORY_PRESET
        try:
            return self._read_store_target(number)
        except InterruptedError:
            raise
        except (DspError, OSError) as exc:
            self._needs_reconnect = True
            raise DspError("reconnect_required") from exc

    def recall_preset(self, baseline: PresetSlot) -> tuple[Literal["verified", "stale"], PresetSlot]:
        self._check_preset_operation(baseline, 0)
        if not baseline.occupied:
            raise DspError("preset_empty")
        current = self._preflight_preset(baseline.number)
        if current != baseline:
            return "stale", current

        self._prepare_write()
        try:
            self._query(0x20, (current.number,), reply_command=0x01, matches=lambda data: len(data) == 4,
                        retry=False, timeout=PRESET_ACK_TIMEOUT)
            if self._read_active_slot() != current.number:
                raise DspError("invalid_preset_slot")
            blocks = self._read_blocks(range(PROFILES[self.firmware].block_count))
            start = ACTIVE_PRESET_NAME_OFFSET
            end = start + PRESET_NAME_SIZE
            expected_name = current.raw_name.rstrip(b" \x00")
            if blocks[0][start:end].rstrip(b" \x00") != expected_name:
                raise DspError("invalid_preset_name")
            settings = decode_settings(self.firmware, blocks, include_timing=True)
            if any(None in (row.gain_db, row.muted, row.delay_ms, row.polarity_inverted) for row in settings):
                raise DspError("invalid_preset_settings")
            # Recheck both when another controller might have changed the preset during the dump.
            if self._read_blocks((0,))[0][start:end].rstrip(b" \x00") != expected_name:
                raise DspError("invalid_preset_name")
            if self._read_active_slot() != current.number:
                raise DspError("invalid_preset_slot")
        except InterruptedError:
            self._needs_reconnect = True
            raise
        except (DspError, OSError) as exc:
            self._needs_reconnect = True
            raise DspError("preset_unverified", current.label) from exc

        self._blocks = blocks
        self.settings = settings
        self.channel_name_records = read_channel_name_records(self.firmware, blocks)
        self.fir_modes = self._decode_fir_modes()
        self.active_preset = ActivePreset(current.number, decode_active_preset_name(blocks))
        self._needs_meter_after_preset = True
        return "verified", current

    def store_preset(
        self, baseline: PresetSlot, name: str, *, overwrite: bool,
    ) -> tuple[Literal["verified", "stale"], PresetSlot]:
        self._check_preset_operation(baseline, 1)
        if type(overwrite) is not bool or overwrite != baseline.occupied:
            raise DspError("confirm_preset_overwrite")
        raw_name = encode_preset_name(name)
        current = self._preflight_preset(baseline.number)
        if current != baseline:
            return "stale", current

        fir = self.firmware == FIR_FIRMWARE

        def name_ack(reply: bytes) -> bool:
            return len(reply) == 4 or (fir and len(reply) == 5 + PRESET_NAME_SIZE
                                       and reply[4] <= slot_count(self.firmware) and reply[5:] == raw_name)

        self._prepare_write()
        try:
            self._query(0x26, tuple(raw_name), reply_command=0x01, matches=name_ack, retry=False)
            # Separate the identical write ACKs with a correlated directory read.
            if self._read_store_target(current.number) != baseline:
                raise DspError("preset_slot_changed_after_naming")
            self._prepare_write()
            self._query(0x21, (current.number,), reply_command=0x01, matches=lambda data: len(data) == 4,
                        timeout=PRESET_ACK_TIMEOUT, retry=False)
            self._prepare_write()
            self._query(0x12, reply_command=0x01, matches=lambda data: len(data) == 4, retry=False)
            stored = self._read_store_target(current.number)
            expected = raw_name.rstrip(b" ")
            if not stored.occupied or stored.raw_name.rstrip(b" \x00") != expected:
                raise DspError("invalid_stored_preset")
            active = self._read_blocks((0,))
            active_slot = self._read_active_slot()
            start = ACTIVE_PRESET_NAME_OFFSET
            active_name = active[0][start:start + PRESET_NAME_SIZE].rstrip(b" \x00")
            if fir and (active_slot != current.number or active_name != expected):
                raise DspError("invalid_stored_preset")
        except InterruptedError:
            self._needs_reconnect = True
            raise
        except (DspError, OSError) as exc:
            self._needs_reconnect = True
            raise DspError("store_unverified", current.label) from exc

        self.active_preset = ActivePreset(active_slot, decode_active_preset_name(active))
        self._needs_meter_after_preset = True
        return "verified", stored

    def _check_matrix_edit(self, index: int, baseline: MatrixRow) -> None:
        self._check_channel(index, editing=True)
        if index < FIRST_OUTPUT:
            raise DspError("invalid_matrix_output")
        if not isinstance(baseline, MatrixRow):
            raise DspError("unknown_setting", CHANNELS[index])

    def set_route(
        self, index: int, mask: int, baseline: MatrixRow,
    ) -> tuple[Literal["verified", "stale", "mismatch"], MatrixRow | None]:
        self._check_matrix_edit(index, baseline)
        if type(mask) is not int or not 0 <= mask <= MAX_MASK:
            raise DspError("invalid_route_mask")
        return self._apply_matrix(index, 0x3A, (mask,), baseline, replace(baseline, mask=mask))

    def set_matrix_gain(
        self, index: int, input_index: int, db: float, baseline: MatrixRow,
    ) -> tuple[Literal["verified", "stale", "mismatch"], MatrixRow | None]:
        self._check_matrix_edit(index, baseline)
        if type(input_index) is not int or not 0 <= input_index < FIRST_OUTPUT:
            raise DspError("invalid_matrix_input")
        raw = matrix_gain_word(self.firmware, db)
        gains = list(baseline.gains_raw)
        gains[input_index] = raw
        args = (input_index, *raw.to_bytes(2, "little"))
        return self._apply_matrix(index, 0x41, args, baseline, replace(baseline, gains_raw=tuple(gains)))

    def _apply_matrix(
        self, index: int, command: int, args: tuple[int, ...], baseline: MatrixRow, target: MatrixRow,
    ) -> tuple[Literal["verified", "stale", "mismatch"], MatrixRow | None]:
        blocks = matrix_blocks(self.firmware, index)
        try:
            before = decode_matrix_row(self.firmware, index, self._read_blocks(blocks))
        except InterruptedError:
            raise
        except (DspError, OSError) as exc:
            self._needs_reconnect = True
            raise DspError("reconnect_required", CHANNELS[index]) from exc
        if before != baseline:
            return "stale", before
        self._write_and_refresh(index, command, args, blocks)
        actual = decode_matrix_row(self.firmware, index, self._blocks)
        return ("verified" if actual == target else "mismatch"), actual

    def set_peq(
        self, index: int, band: int, values: PeqValues, baseline: PeqBand,
    ) -> tuple[Literal["verified", "stale", "mismatch"], PeqBand | None]:
        self._check_channel(index, editing=True)
        if type(band) is not int or not 0 <= band < peq_band_count(index):
            raise DspError("invalid_peq_band")
        if not isinstance(baseline, PeqBand):
            raise DspError("unknown_setting", CHANNELS[index])
        target = encode_peq_band(values, baseline)
        blocks = peq_blocks(self.firmware, index, band)
        try:
            before = decode_peq_band(self.firmware, index, band, self._read_blocks(blocks))
        except InterruptedError:
            raise
        except (DspError, OSError) as exc:
            self._needs_reconnect = True
            raise DspError("reconnect_required", CHANNELS[index]) from exc
        if before != baseline:
            return "stale", before
        self._write_and_refresh(index, 0x33, target.write_args(band), blocks)
        actual = decode_peq_band(self.firmware, index, band, self._blocks)
        return ("verified" if actual == target else "mismatch"), actual

    def _apply(
        self, index: int, command: int, args: tuple[int, ...], block: int, field: str, expected: float | bool,
    ) -> bool:
        if getattr(self.settings[index], field) is None:
            raise DspError("unknown_setting", CHANNELS[index])
        self._write_and_refresh(index, command, args, (block,))
        return getattr(self.settings[index], field) == expected

    def _read_blocks(self, blocks: range | tuple[int, ...]) -> dict[int, bytes]:
        self._check_cancelled()
        fresh = {}
        for block in blocks:
            self._discard_tcp_replies()
            fresh[block] = self._read_block(block)
        return fresh

    def _read_dynamics_blocks(self, blocks: tuple[int, ...]) -> dict[int, bytes]:
        fresh = self._read_blocks(blocks)
        if self.firmware == CLASSIC_FIRMWARE:
            self._blocks.update(fresh)
        return fresh

    def _refresh_blocks(self, blocks: range | tuple[int, ...]) -> None:
        self._blocks.update(self._read_blocks(blocks))
        self.settings = decode_settings(self.firmware, self._blocks, include_timing=True)

    def _prepare_write(self) -> None:
        self._check_cancelled()
        try:
            self._discard_tcp_replies()
        except InterruptedError:
            raise
        except (DspError, OSError) as exc:
            self._needs_reconnect = True
            raise DspError("reconnect_required") from exc

    def _write_and_refresh(
        self, index: int, command: int, args: tuple[int, ...], blocks: range | tuple[int, ...],
    ) -> None:
        self._prepare_write()
        try:
            self._query(command, (index, *args), reply_command=0x01, matches=lambda data: len(data) == 4)
        except InterruptedError:
            raise
        except (DspError, OSError) as exc:
            self._needs_reconnect = True
            raise DspError("write_unacknowledged", CHANNELS[index]) from exc
        try:
            self._refresh_blocks(blocks)
        except InterruptedError:
            raise
        except (DspError, OSError) as exc:
            self._needs_reconnect = True
            raise DspError("readback_failed", CHANNELS[index]) from exc
