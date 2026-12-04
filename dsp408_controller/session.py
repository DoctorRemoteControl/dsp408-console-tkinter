"""DSP startup, metering and verified device control."""

from collections.abc import Callable
from dataclasses import replace
from hashlib import sha256
from struct import pack, unpack_from
from threading import Event
from time import monotonic
from typing import Literal, TypeVar

from .compressors import (
    CompressorState, CompressorValues, compressor_blocks, compressor_indices, decode_compressor, encode_compressor,
)
from .equalizer import (
    PeqBand, PeqValues, compact_peq_expected, compact_peq_state, decode_peq_band, encode_peq_band,
    expected_peq_blocks, peq_band_count, peq_blocks, supports_compact_peq,
)
from .fir_coefficients import FIRST_TAP, coefficient_windows, decode_coefficient_window
from .fir_generator import (
    GENERATOR_OUTPUTS, FirGeneratorState, FirGeneratorValues, decode_generator, encode_generator, generator_blocks,
)
from .gates import GateState, GateValues, decode_gate, encode_gate, gate_blocks, gate_indices
from .link_groups import (
    FIR_LINK_LAYOUT, FIR_TAP_LIMIT, Endpoint, LinkEdit, LinkEditLayout, LinkEditPlan, LinkEditRequest, active_fir_taps,
    link_edit_layout, supports_link_edit,
)
from .links import HidLink, Link, TcpLink, remaining
from .limiters import LimiterState, LimiterValues, decode_limiter, encode_limiter, limiter_blocks, limiter_indices
from .mini import MiniPresetSlot, MiniSettings, channel_name as mini_name, decode_mini_settings
from .presets import FACTORY_PRESET, USB_PRESET_FIRMWARE, PresetDirectory, PresetSlot, encode_preset_name, slot_count
from .protocol import (
    ACTIVE_PRESET_NAME_OFFSET, BLOCK_SIZE, CHANNEL_LINK_FIRMWARES, CHANNEL_NAME_SIZE, CHANNELS, CLASSIC_FIRMWARE,
    CLASSIC_PROFILE, CLASSIC_READ_ONLY_FIRMWARE, COMPACT_METER_LAYOUTS, CROSSOVER_MODES, DELAY_OFFSET, FIR_FIRMWARE,
    FIR_LINK_READ_ONLY_FIRMWARE, FIR_MODES, FIR_PROFILE, FIRST_OUTPUT, MINI_FIRMWARE, MINI_LAST_BLOCK, MINI_METER_BLOCKS,
    MUTE_BLOCK, POLARITY_OFFSET, PRESET_NAME_SIZE, PROFILES,
    ActivePreset, CrossoverPair, DspError, FirMode, LinkGroup, Meter, Settings,
    _read_field, channel_link_addresses, channel_scalar_blocks, classic_meter_blocks, compact_crossover_link_addresses,
    compact_gain_address, compact_mute_address, compact_scalar_blocks,
    crossover_blocks, crossover_frequency_word, crossover_link_addresses, crossover_location,
    decode_active_preset_name, decode_compact_scalars,
    decode_crossover, decode_fir_mode, decode_label, decode_link_bank, decode_meters, decode_mini_meters, decode_settings,
    delay_word, encode_channel_name, fir_mode_address, gain_word, identify, is_independent_link_target,
    is_meter_only_firmware, is_reply,
    meter_channel_indices, read_channel_name_records, read_word, required_blocks, supports_compact_crossover,
    supports_compact_scalars,
)
from .routing import (
    MatrixRow, decode_matrix_row, matrix_blocks, matrix_gain_word, matrix_input_count,
    matrix_output_indices, supports_compact_matrix,
)
from .tone import (
    ANALOG_SOURCE, CLASSIC_TEST_TONE_OFFSET, SINE_FREQUENCIES_HZ, SINE_SOURCE, TestToneState,
    supports_test_tone_read, supports_test_tone_write,
)

FIR_WINDOWS = (0, 157, 315, 472, 630, 708, 787, 866, 945, 1024, 1102, 1181)
LAN_STARTUP_READS = (0x10, 0x13, 0x2C, 0x22, 0x14, 0x29, 0x56, 0x27)
REQUEST_TIMEOUT = 1.2
METER_GRACE_TIMEOUT = 1.2
STARTUP_READ_TIMEOUT = 0.5
PRESET_ACK_TIMEOUT = 10.0
FIR_EXPORT_TIMEOUT = 10.0
FIR_FILENAME_OFFSET = 1460
FIR_FILENAME_SIZE = 8
LINK_EDIT_ACK_TIMEOUT = 10.0
MAX_CONFIGURATION_PASSES = 3
MAX_CONSECUTIVE_MISSES = 3
DynamicsState = TypeVar("DynamicsState", GateState, CompressorState, LimiterState)


class DspSession:
    def __init__(self, link: Link, cancelled: Event | None = None, *, pending_link_edit: bool = False):
        self.link = link
        self.cancelled = cancelled
        self._needs_reconnect = False
        self.firmware = ""
        self._test_tone: TestToneState | None = None
        self.mini_input_flags: tuple[bool | None, bool | None] | None = None
        self._needs_meter_after_preset = False
        if not link.usb:
            self._wait_for_ready()
        self._query(0x10, matches=lambda data: len(data) == 5)
        self._wire_identity = self._query(0x13)[4:]
        self.firmware = identify(self._wire_identity)
        self.active_preset: ActivePreset | None = None
        if self.meter_only:
            mini = self.firmware in MINI_FIRMWARE
            if mini and not link.usb:
                raise DspError("mini_usb_only")
            if mini:
                meter_blocks = MINI_METER_BLOCKS
            elif self.firmware == FIR_LINK_READ_ONLY_FIRMWARE:
                meter_blocks = ()
            else:
                meter_blocks = classic_meter_blocks(self.firmware)
            blocks = meter_blocks + crossover_blocks(self.firmware)
            if self.compact_scalars:
                blocks += compact_scalar_blocks(self.firmware)
            self._blocks = self._read_blocks(tuple(dict.fromkeys(blocks)))
            self.channel_name_records = (None,) * len(CHANNELS)
            self.settings = (decode_compact_scalars(self.firmware, self._blocks) if self.compact_scalars
                             else (Settings(None, None),) * len(CHANNELS))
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
            if not (pending_link_edit and supports_link_edit(self.firmware, usb=link.usb)):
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

    @property
    def compact_scalars(self) -> bool:
        return not self.link.usb and supports_compact_scalars(self.firmware)

    @property
    def fir_usb_channel_edits(self) -> bool:
        return self.firmware == FIR_FIRMWARE and isinstance(self.link, HidLink)

    @property
    def usb_processing_edits(self) -> bool:
        return self.firmware in (FIR_FIRMWARE, CLASSIC_FIRMWARE) and isinstance(self.link, HidLink)

    @property
    def presets_supported(self) -> bool:
        return self.firmware in USB_PRESET_FIRMWARE if self.link.usb else not self.meter_only

    @property
    def compact_dynamics(self) -> bool:
        return not self.link.usb and self.firmware in COMPACT_METER_LAYOUTS

    @property
    def test_tone(self) -> TestToneState | None:
        return self._test_tone if not self._needs_reconnect else None

    def _decode_fir_modes(self) -> tuple[FirMode | None, ...]:
        return tuple(decode_fir_mode(fir_mode_address(self.firmware, index), self._blocks)
                     for index in range(len(CHANNELS)))

    def read_fir_mode(self, index: int) -> FirMode | None:
        self._check_channel(index)
        address = fir_mode_address(self.firmware, index)
        if address is None:
            raise DspError("fir_mode_unavailable", CHANNELS[index])
        self._blocks.update(self._read_blocks((address // BLOCK_SIZE,)))
        self.fir_modes = self._decode_fir_modes()
        return self.fir_modes[index]

    def read_channel_settings(self) -> tuple[Settings, ...]:
        if self.fir_usb_channel_edits:
            self._refresh_blocks(channel_scalar_blocks(self.firmware))
        return self.settings

    @property
    def channel_names(self) -> tuple[str | None, ...]:
        return tuple(decode_label(record) if record is not None else None for record in self.channel_name_records)

    @property
    def crossovers(self) -> tuple[CrossoverPair | None, ...]:
        return tuple(
            decode_crossover(location, self._blocks) if (location := crossover_location(self.firmware, index)) else None
            for index in range(len(CHANNELS))
        )

    def read_crossovers(self) -> tuple[CrossoverPair | None, ...]:
        self._blocks.update(self._read_blocks(crossover_blocks(self.firmware)))
        return self.crossovers

    def read_link_groups(self) -> tuple[LinkGroup | None, ...]:
        if self.firmware not in CHANNEL_LINK_FIRMWARES:
            raise DspError("read_only")
        starts = (0, FIRST_OUTPUT)
        banks = tuple(channel_link_addresses(self.firmware, start) for start in starts)
        blocks = tuple(address // BLOCK_SIZE for bank in banks for address in bank)
        fresh = self._read_blocks(blocks)
        groups: list[LinkGroup | None] = [None] * len(CHANNELS)
        for start, addresses in zip(starts, banks, strict=True):
            words = tuple(read_word(address, fresh) for address in addresses)
            bank = decode_link_bank(words, start)
            if bank is not None:
                groups[start:start + len(bank)] = bank
        return tuple(groups)

    def _link_edit_layout(self) -> LinkEditLayout:
        if self._needs_reconnect:
            raise DspError("reconnect_required")
        if not self.link_edits_supported:
            raise DspError("read_only")
        return link_edit_layout(self.firmware)

    @property
    def link_edits_supported(self) -> bool:
        if not self.link_edit_endpoint or not supports_link_edit(self.firmware, usb=self.link.usb):
            return False
        return not self.link.usb or self._wire_identity == self.firmware.encode("ascii")

    @property
    def link_edit_endpoint(self) -> Endpoint | None:
        return self.link.endpoint if isinstance(self.link, (TcpLink, HidLink)) else None

    def read_editable_link_groups(self) -> tuple[LinkGroup | None, ...]:
        layout = self._link_edit_layout()
        return layout.groups(layout.masks(self._read_blocks(layout.mask_blocks)))

    def _link_edit_slot(self, layout: LinkEditLayout) -> int:
        self._discard_tcp_replies()
        reply = self._query(0x14, matches=lambda data: len(data) == 5 and data[4] <= layout.max_slot,
                            link_edit=True, retry=False)
        return reply[4]

    def _link_edit_snapshot(self, layout: LinkEditLayout) -> tuple[int, dict[int, bytes], bytes]:
        slot = self._link_edit_slot(layout)
        blocks = self._read_blocks(range(layout.block_count))
        if self._link_edit_slot(layout) != slot:
            raise DspError("link_edit_stale")
        return slot, blocks, b"".join(blocks.values())

    def plan_link_edit(self, operation: str, selected: tuple[int, ...]) -> LinkEditPlan:
        layout = self._link_edit_layout()
        slot, blocks, data = self._link_edit_snapshot(layout)
        edit = LinkEdit.prepare(layout, LinkEditRequest(operation, selected), layout.masks(blocks))
        taps = layout.projected_fir_taps(edit.masks_after(len(edit.rows)), data)
        return LinkEditPlan(edit, self.firmware, self.link_edit_endpoint, slot, sha256(data).hexdigest(),
                            edit.stable_hash(layout, data), taps)

    def apply_link_edit(self, plan: LinkEditPlan, *, resume: bool = False) -> tuple[LinkGroup | None, ...]:
        layout = self._link_edit_layout()
        if plan.firmware != self.firmware or plan.endpoint != self.link_edit_endpoint:
            raise DspError("link_edit_device")
        if self._needs_meter_after_preset:
            raise DspError("preset_waiting_for_meter")
        edit = LinkEdit.prepare(layout, plan.edit.request, plan.edit.before)
        if edit != plan.edit:
            raise DspError("link_edit_stale")
        slot, blocks, data = self._link_edit_snapshot(layout)
        step = edit.progress(layout.masks(blocks))
        if (slot != plan.active_slot or edit.stable_hash(layout, data) != plan.stable_hash
                or (step == 0 and sha256(data).hexdigest() != plan.snapshot_hash)
                or (step != 0 and not resume)):
            raise DspError("link_edit_stale")
        target = edit.masks_after(len(edit.rows))
        if layout.projected_fir_taps(target, data) != plan.fir_taps:
            raise DspError("link_edit_stale")

        try:
            for step, row in enumerate(edit.rows[step:], step + 1):
                if self._link_edit_slot(layout) != plan.active_slot:
                    raise DspError("link_edit_stale")
                self._write_link_edit_command(0x3B, row)
                if layout.masks(self._read_blocks(layout.mask_blocks)) != edit.masks_after(step):
                    raise DspError("link_edit_stale")
            if self._link_edit_slot(layout) != plan.active_slot:
                raise DspError("link_edit_stale")
            self._write_link_edit_command(0x12, ())
            slot, blocks, data = self._link_edit_snapshot(layout)
            if (slot != plan.active_slot or layout.masks(blocks) != target
                    or edit.stable_hash(layout, data) != plan.stable_hash
                    or layout.projected_fir_taps(target, data) != plan.fir_taps):
                raise DspError("link_edit_stale")
        except InterruptedError:
            self._needs_reconnect = True
            raise
        except (DspError, OSError) as exc:
            self._needs_reconnect = True
            raise DspError("link_edit_interrupted") from exc

        self._blocks = blocks
        if self.compact_scalars:
            self.settings = decode_compact_scalars(self.firmware, blocks)
        elif not self.meter_only:
            self.settings = decode_settings(self.firmware, blocks, include_timing=True)
            self.channel_name_records = read_channel_name_records(self.firmware, blocks)
            self.fir_modes = self._decode_fir_modes()
            self.active_preset = ActivePreset(slot, decode_active_preset_name(blocks))
        return layout.groups(target)

    def _write_link_edit_command(self, command: int, args: tuple[int, ...]) -> None:
        self._prepare_write()
        self._query(command, args, reply_command=0x01, matches=lambda data: data == b"\x01\x00\x01\x01",
                    retry=False, timeout=LINK_EDIT_ACK_TIMEOUT, link_edit=True, strict_reply=True)

    def _discard_tcp_replies(self) -> None:
        if isinstance(self.link, TcpLink):
            self.link.discard_pending()

    def _read_block(self, block: int, *, retry: bool = False) -> bytes:
        if self.firmware in MINI_FIRMWARE:
            size = 30 if block == MINI_LAST_BLOCK else BLOCK_SIZE
        else:
            profile = COMPACT_METER_LAYOUTS.get(self.firmware)
            if profile is None:
                profile = PROFILES.get(self.firmware, CLASSIC_PROFILE)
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
        on_delayed: Callable[[], None] | None = None, compact_edit: bool = False,
        link_edit: bool = False, strict_reply: bool = False, usb_edit: bool = False, usb_preset_write: bool = False,
    ) -> bytes:
        if self._needs_reconnect:
            raise DspError("reconnect_required")
        checked_link_edit = (link_edit and self.link_edits_supported
                             and (command, len(args)) in ((0x14, 0), (0x3B, 2), (0x12, 0)))
        if command == 0x3B and not checked_link_edit:
            raise DspError("read_only")
        if command == 0x39:
            # Test tone writes require validation and readback in set_test_tone.
            raise DspError("read_only")
        compact_write = compact_edit and not self.link.usb and (
            (supports_compact_crossover(self.firmware) and command in (0x31, 0x32) and len(args) == 4)
            or (self.compact_scalars and command in (0x34, 0x38) and len(args) == 3)
            or (self.compact_scalars and command == 0x35 and len(args) == 2)
            or (supports_compact_peq(self.firmware) and command == 0x33 and len(args) == 9)
            or (supports_compact_matrix(self.firmware) and (command, len(args)) in ((0x3A, 2), (0x41, 4)))
            or (self.compact_dynamics and (command, len(args)) in ((0x3E, 9), (0x30, 11), (0x3F, 9)))
        )
        usb_preset_read = self.link.usb and self.presets_supported and (
            (command in (0x14, 0x22) and not args)
            or (command == 0x29 and len(args) == 1 and 0 <= args[0] < slot_count(self.firmware))
        )
        checked_preset_write = (usb_preset_write and self.link.usb and self.presets_supported
                                and (command, len(args)) in ((0x12, 0), (0x20, 1), (0x21, 1), (0x26, PRESET_NAME_SIZE)))
        if self.meter_only and command not in (0x27, 0x40) and not (
            compact_write or usb_preset_read or checked_link_edit or checked_preset_write
        ):
            raise DspError("read_only")
        expected = command if reply_command is None else reply_command
        attempts = 2 if retry and not self.link.usb and command in LAN_STARTUP_READS else 1
        payload = bytes((0, 1, len(args) + 1, command, *args))
        return self._exchange(payload, expected, matches=matches, optional=optional, attempts=attempts,
                              timeout=timeout, on_delayed=on_delayed, strict_reply=strict_reply,
                              mini_link_edit=checked_link_edit and isinstance(self.link, HidLink),
                              usb_edit=usb_edit, usb_preset_read=usb_preset_read, usb_preset_write=checked_preset_write)

    def _exchange(
        self, payload: bytes, expected: int, *, matches: Callable[[bytes], bool] | None = None,
        optional: bool = False, attempts: int = 1,
        timeout: float | None = None, on_delayed: Callable[[], None] | None = None, strict_reply: bool = False,
        mini_link_edit: bool = False, usb_edit: bool = False, usb_preset_read: bool = False,
        usb_preset_write: bool = False,
    ) -> bytes:
        command = payload[3]
        for attempt in range(attempts):
            self._check_cancelled()
            window = STARTUP_READ_TIMEOUT if optional else REQUEST_TIMEOUT
            deadline = monotonic() + (window if timeout is None else timeout)
            try:
                if usb_edit and isinstance(self.link, HidLink):
                    self.link.send_channel_edit(payload, deadline, firmware=self.firmware)
                elif usb_preset_read and isinstance(self.link, HidLink):
                    self.link.send_preset_read(payload, deadline, firmware=self.firmware)
                elif usb_preset_write and isinstance(self.link, HidLink):
                    self.link.send_preset_write(payload, deadline, firmware=self.firmware)
                elif mini_link_edit:
                    self.link.send_mini_link_edit(payload, deadline, firmware=self._wire_identity.decode("ascii"))
                else:
                    self.link.send(payload, deadline)
            except TimeoutError as exc:
                # A send timeout can leave part of a TCP frame on the wire.
                raise DspError("send_timeout", f"0x{command:02X}") from exc
            try:
                if strict_reply:
                    self._check_cancelled()
                    reply = self.link.receive(deadline)
                    if not is_reply(reply, expected) or (matches is not None and not matches(reply)):
                        raise DspError("invalid_reply", f"0x{command:02X}")
                    return reply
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

    def _check_channel(
        self, index: int, *, editing: bool = False, compact_edit: bool = False, allow_read_only: bool = False,
        usb_edit: bool = False,
    ) -> None:
        if self._needs_reconnect:
            raise DspError("reconnect_required")
        restricted_read = allow_read_only and not editing
        usb_read_only = self.link.usb and not usb_edit
        if (self.meter_only and not (compact_edit or restricted_read)) or (editing and usb_read_only):
            raise DspError("read_only")
        if editing and self._needs_meter_after_preset:
            raise DspError("preset_waiting_for_meter")
        if type(index) is not int or not 0 <= index < len(CHANNELS):
            raise DspError("invalid_channel")

    def set_gain(self, index: int, value: float, *, reviewed: Settings | None = None) -> bool:
        self._check_channel(index, editing=True, compact_edit=self.compact_scalars, usb_edit=self.fir_usb_channel_edits)
        raw = gain_word(value)
        if self.compact_scalars:
            return self._apply_compact_scalar(index, 0x34, raw, reviewed)
        return self._apply_channel_scalar(index, 0x34, raw, "gain_db", reviewed)

    def set_mute(self, index: int, muted: bool, *, reviewed: Settings | None = None) -> bool:
        self._check_channel(index, editing=True, compact_edit=self.compact_scalars, usb_edit=self.fir_usb_channel_edits)
        if type(muted) is not bool:
            raise DspError("invalid_mute")
        if self.compact_scalars:
            return self._apply_compact_scalar(index, 0x35, int(muted), reviewed)
        return self._apply_channel_scalar(index, 0x35, int(muted), "muted", reviewed)

    def set_delay(self, index: int, ms: float, *, reviewed: Settings | None = None) -> bool:
        self._check_channel(index, editing=True, compact_edit=self.compact_scalars, usb_edit=self.fir_usb_channel_edits)
        raw = delay_word(ms)
        if self.compact_scalars:
            return self._apply_compact_scalar(index, 0x38, raw, reviewed)
        return self._apply_channel_scalar(index, 0x38, raw, "delay_ms", reviewed)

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

    def set_polarity(self, index: int, inverted: bool, *, reviewed: Settings | None = None) -> bool:
        self._check_channel(index, editing=True, usb_edit=self.fir_usb_channel_edits)
        if type(inverted) is not bool:
            raise DspError("invalid_polarity")
        return self._apply_channel_scalar(index, 0x36, int(inverted), "polarity_inverted", reviewed)

    def set_fir_mode(
        self, index: int, mode: FirMode, expected_mode: FirMode,
    ) -> Literal["verified", "stale", "mismatch"]:
        self._check_channel(index, editing=True, usb_edit=self.fir_usb_channel_edits)
        address = fir_mode_address(self.firmware, index)
        if address is None:
            raise DspError("fir_mode_unavailable", CHANNELS[index])
        if mode not in FIR_MODES or expected_mode not in FIR_MODES:
            raise DspError("invalid_fir_mode")
        usb = self.fir_usb_channel_edits
        check_taps = usb and mode == "fir"
        blocks = (address // BLOCK_SIZE,)
        if usb:
            blocks = range(FIR_PROFILE.block_count) if check_taps else tuple(dict.fromkeys((*blocks, *FIR_LINK_LAYOUT.mask_blocks)))
        try:
            fresh = self._read_blocks(blocks)
            before = decode_fir_mode(address, fresh)
        except InterruptedError:
            raise
        except (DspError, OSError) as exc:
            self._needs_reconnect = True
            raise DspError("reconnect_required", CHANNELS[index]) from exc

        status: Literal["verified", "stale", "mismatch"] = "stale"
        actual = before
        if before == expected_mode:
            if usb:
                masks = FIR_LINK_LAYOUT.masks(fresh)
                groups = FIR_LINK_LAYOUT.groups(masks)
                if groups[index] is None or groups[index].members != (index,):
                    raise DspError("fir_mode_linked", CHANNELS[index])
            if check_taps:
                if None in groups:
                    raise DspError("fir_mode_links_unknown", CHANNELS[index])
                projected = bytearray().join(fresh.values())
                projected[address] = 1
                taps = active_fir_taps(masks, projected)
                if taps > FIR_TAP_LIMIT:
                    raise DspError("fir_mode_budget", f"{taps} / {FIR_TAP_LIMIT} taps")
            self._write_and_refresh(index, 0x4C, (FIR_MODES.index(mode),), blocks)
            actual = decode_fir_mode(address, self._blocks)
            if usb and (actual != mode or FIR_LINK_LAYOUT.masks(self._blocks) != masks):
                self._needs_reconnect = True
                raise DspError("fir_mode_unverified", CHANNELS[index])
            if check_taps:
                observed = b"".join(self._blocks[block] for block in blocks)
                if active_fir_taps(masks, observed) > FIR_TAP_LIMIT:
                    self._needs_reconnect = True
                    raise DspError("fir_mode_unverified", CHANNELS[index])
            status = "verified" if actual == mode else "mismatch"
        self.fir_modes = (*self.fir_modes[:index], actual, *self.fir_modes[index + 1:])
        return status

    def set_crossover(self, index: int, selected_pass: int, hz: float, mode: int, baseline: CrossoverPair) -> bool:
        compact = supports_compact_crossover(self.firmware)
        self._check_channel(index, editing=True, compact_edit=compact, usb_edit=self.fir_usb_channel_edits)
        location = crossover_location(self.firmware, index)
        if location is None:
            raise DspError("invalid_channel")
        if type(selected_pass) is not int or selected_pass not in (0, 1):
            raise DspError("invalid_crossover_pass")
        if type(mode) is not int or not 0 <= mode < len(CROSSOVER_MODES):
            raise DspError("invalid_crossover_mode")
        frequency = crossover_frequency_word(hz)
        address, size = location
        link_addresses = crossover_link_addresses(self.firmware, index)
        blocks = tuple(dict.fromkeys((
            *range(address // BLOCK_SIZE, (address + size - 1) // BLOCK_SIZE + 1),
            *(link // BLOCK_SIZE for link in link_addresses),
        )))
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
        links = tuple(read_word(address, self._blocks) for address in link_addresses)
        if link_addresses and not is_independent_link_target(links, index):
            raise DspError("crossover_linked", CHANNELS[index])
        updated = replace(before[selected_pass], frequency_raw=frequency, mode=mode)
        expected = (updated, before[1]) if selected_pass == 0 else (before[0], updated)
        command = 0x32 if selected_pass == 0 else 0x31
        args = (*frequency.to_bytes(2, "little"), mode)
        if updated.q_raw is not None:
            args += (updated.q_raw,)
        selector = index - 2 if compact and index >= FIRST_OUTPUT else index
        self._write_and_refresh(index, command, args, blocks, selector=selector if compact else None)
        verified = decode_crossover(location, self._blocks) == expected
        links_changed = links != tuple(read_word(address, self._blocks) for address in link_addresses)
        if links_changed or ((compact or self.fir_usb_channel_edits or self.firmware == CLASSIC_FIRMWARE) and not verified):
            self._needs_reconnect = True
            raise DspError("crossover_unverified", CHANNELS[index])
        return verified

    def read_peq(self, index: int) -> tuple[PeqBand | None, ...]:
        compact = supports_compact_peq(self.firmware) and not self.link.usb
        self._check_channel(index, compact_edit=compact)
        if compact and index not in meter_channel_indices(self.firmware):
            raise DspError("invalid_channel")
        blocks = self._read_blocks(peq_blocks(self.firmware, index))
        return tuple(decode_peq_band(self.firmware, index, band, blocks) for band in range(peq_band_count(index)))

    def read_matrix(self) -> tuple[MatrixRow | None, ...]:
        compact = supports_compact_matrix(self.firmware) and not self.link.usb
        self._check_channel(FIRST_OUTPUT, compact_edit=compact)
        blocks = self._read_blocks(matrix_blocks(self.firmware))
        return tuple(decode_matrix_row(self.firmware, output, blocks) for output in matrix_output_indices(self.firmware))

    def _check_test_tone(self, *, write: bool = False) -> None:
        supports = supports_test_tone_write if write else supports_test_tone_read
        if not supports(self.firmware, usb=self.link.usb):
            raise DspError("read_only")
        if self._needs_reconnect:
            raise DspError("reconnect_required")

    def _read_test_tone(self) -> TestToneState:
        if self.firmware in (CLASSIC_FIRMWARE, CLASSIC_READ_ONLY_FIRMWARE):
            block, offset = CLASSIC_PROFILE.block_count - 1, CLASSIC_TEST_TONE_OFFSET
        else:
            profile = COMPACT_METER_LAYOUTS[self.firmware]
            block, offset = profile.block_count - 1, profile.test_tone_offset
        data = self._read_blocks((block,))[block]
        return TestToneState(*unpack_from("<HH", data, offset))

    def read_test_tone(self) -> TestToneState:
        self._check_test_tone()
        self._test_tone = None
        try:
            self._test_tone = self._read_test_tone()
        except (DspError, OSError):
            self._needs_reconnect = True
            raise
        return self._test_tone

    def set_test_tone(
        self, source: int, sine_selector: int | None = None, *, reviewed: TestToneState | None = None,
    ) -> TestToneState:
        self._check_test_tone(write=True)
        if type(source) is not int or not ANALOG_SOURCE <= source <= SINE_SOURCE:
            raise DspError("invalid_test_tone")
        if sine_selector is not None and (
            source != SINE_SOURCE or type(sine_selector) is not int
            or not 0 <= sine_selector < len(SINE_FREQUENCIES_HZ)
        ):
            raise DspError("invalid_test_tone")

        if sine_selector is None or reviewed is not None:
            stored = self.read_test_tone()
            if reviewed is not None and stored != reviewed:
                raise DspError("test_tone_changed")
            if sine_selector is None:
                if stored.frequency_hz is not None:
                    sine_selector = stored.sine_selector
                elif source == ANALOG_SOURCE:
                    sine_selector = 0
                else:
                    raise DspError("test_tone_selector_unknown")

        self._test_tone = None
        self._prepare_write()
        try:
            payload = bytes((0, 1, 3, 0x39, source, sine_selector))
            self._exchange(payload, 0x01, matches=lambda data: data == b"\x01\x00\x01\x01")
        except InterruptedError:
            self._needs_reconnect = True
            raise
        except (DspError, OSError) as exc:
            self._needs_reconnect = True
            raise DspError("write_unacknowledged") from exc
        try:
            actual = self._read_test_tone()
        except InterruptedError:
            self._needs_reconnect = True
            raise
        except (DspError, OSError) as exc:
            self._needs_reconnect = True
            raise DspError("readback_failed") from exc
        if actual != TestToneState(source, sine_selector):
            self._needs_reconnect = True
            raise DspError("test_tone_unverified")
        self._test_tone = actual
        return actual

    def _check_dynamics_read(self, index: int) -> None:
        self._check_channel(index, compact_edit=self.compact_dynamics,
                            allow_read_only=self.firmware == CLASSIC_READ_ONLY_FIRMWARE)

    def read_gates(self) -> tuple[GateState | None, ...]:
        self._check_dynamics_read(0)
        blocks = self._read_blocks(gate_blocks(self.firmware))
        return tuple(decode_gate(self.firmware, index, blocks) for index in gate_indices(self.firmware))

    def set_gate(
        self, index: int, values: GateValues, baseline: GateState,
    ) -> tuple[Literal["verified", "stale", "mismatch"], GateState | None]:
        self._check_channel(index, editing=True, compact_edit=self.compact_dynamics, usb_edit=self.usb_processing_edits)
        if index not in gate_indices(self.firmware):
            raise DspError("invalid_gate_input")
        if not isinstance(baseline, GateState):
            raise DspError("unknown_setting", CHANNELS[index])
        target = encode_gate(values)
        blocks = gate_blocks(self.firmware, index)
        return self._set_dynamics(index, 0x3E, target, baseline, blocks, decode_gate)

    def read_compressors(self) -> tuple[CompressorState | None, ...]:
        indices = compressor_indices(self.firmware)
        self._check_dynamics_read(indices.start)
        blocks = self._read_dynamics_blocks(compressor_blocks(self.firmware))
        return tuple(decode_compressor(self.firmware, index, blocks) for index in indices)

    def set_compressor(
        self, index: int, values: CompressorValues, baseline: CompressorState,
    ) -> tuple[Literal["verified", "stale", "mismatch"], CompressorState | None]:
        self._check_channel(index, editing=True, compact_edit=self.compact_dynamics, usb_edit=self.usb_processing_edits)
        if index not in compressor_indices(self.firmware):
            raise DspError("invalid_compressor_channel")
        if not isinstance(baseline, CompressorState) or not baseline.writable:
            raise DspError("unknown_setting", CHANNELS[index])
        target = encode_compressor(self.firmware, values, baseline)
        blocks = compressor_blocks(self.firmware, index)
        return self._set_dynamics(index, 0x30, target, baseline, blocks, decode_compressor)

    def read_fir_backup(self, index: int) -> tuple[str, tuple[float, ...]]:
        coefficients = self.read_fir_coefficients(index)
        address = FIR_FILENAME_OFFSET + index * FIR_FILENAME_SIZE
        blocks = range(address // BLOCK_SIZE, (address + FIR_FILENAME_SIZE - 1) // BLOCK_SIZE + 1)
        record = _read_field(address, FIR_FILENAME_SIZE, self._read_blocks(blocks))
        if record is None:
            raise DspError("configuration_incomplete")
        return decode_label(record) or "", coefficients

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
        self._check_dynamics_read(FIRST_OUTPUT)
        blocks = self._read_dynamics_blocks(limiter_blocks(self.firmware))
        return tuple(decode_limiter(self.firmware, index, blocks) for index in limiter_indices(self.firmware))

    def set_limiter(
        self, index: int, values: LimiterValues, baseline: LimiterState,
    ) -> tuple[Literal["verified", "stale", "mismatch"], LimiterState | None]:
        self._check_channel(index, editing=True, compact_edit=self.compact_dynamics, usb_edit=self.usb_processing_edits)
        if index not in limiter_indices(self.firmware):
            raise DspError("invalid_limiter_output")
        if not isinstance(baseline, LimiterState) or not baseline.writable:
            raise DspError("unknown_setting", CHANNELS[index])
        target = encode_limiter(self.firmware, values)
        blocks = limiter_blocks(self.firmware, index)
        return self._set_dynamics(index, 0x3F, target, baseline, blocks, decode_limiter)

    def _set_dynamics(
        self, index: int, command: int, target: DynamicsState, baseline: DynamicsState,
        blocks: tuple[int, ...], decode: Callable[[str, int, dict[int, bytes]], DynamicsState | None],
    ) -> tuple[Literal["verified", "stale", "mismatch"], DynamicsState | None]:
        if self.compact_dynamics:
            return self._set_compact_dynamics(index, command, target, baseline, blocks, decode)
        try:
            before = decode(self.firmware, index, self._read_dynamics_blocks(blocks))
        except InterruptedError:
            raise
        except (DspError, OSError) as exc:
            self._needs_reconnect = True
            raise DspError("reconnect_required", CHANNELS[index]) from exc
        if before != baseline:
            return "stale", before
        self._write_and_refresh(index, command, target.write_args(), blocks)
        actual = decode(self.firmware, index, self._blocks)
        if self.usb_processing_edits and actual != target:
            self._needs_reconnect = True
            raise DspError("dynamics_unverified", CHANNELS[index])
        return ("verified" if actual == target else "mismatch"), actual

    def _set_compact_dynamics(
        self, index: int, command: int, target: DynamicsState, baseline: DynamicsState,
        blocks: tuple[int, ...], decode: Callable[[str, int, dict[int, bytes]], DynamicsState | None],
    ) -> tuple[Literal["verified", "stale"], DynamicsState | None]:
        link_addresses = compact_crossover_link_addresses(self.firmware, index)
        blocks = tuple(dict.fromkeys((*blocks, *(address // BLOCK_SIZE for address in link_addresses))))
        try:
            before_blocks = self._read_dynamics_blocks(blocks)
            before = decode(self.firmware, index, before_blocks)
            links = tuple(read_word(address, before_blocks) for address in link_addresses)
        except InterruptedError:
            raise
        except (DspError, OSError) as exc:
            self._needs_reconnect = True
            raise DspError("reconnect_required", CHANNELS[index]) from exc
        if before != baseline:
            return "stale", before
        if not is_independent_link_target(links, index):
            raise DspError("dynamics_linked", CHANNELS[index])

        encoded = bytes(target.write_args())
        if isinstance(baseline, GateState):
            expected = encoded
        elif baseline.revision is None:
            raise DspError("unknown_setting", CHANNELS[index])
        elif isinstance(baseline, CompressorState):
            expected = encoded + baseline.revision[len(encoded):]
        else:
            expected = baseline.revision[:-len(encoded)] + encoded
        selector = index if index < FIRST_OUTPUT else index - 2
        self._write_and_refresh(index, command, tuple(encoded), blocks, selector=selector)
        actual = decode(self.firmware, index, self._blocks)
        observed = None
        if isinstance(actual, GateState):
            observed = bytes(actual.write_args())
        elif actual is not None:
            observed = actual.revision
        if observed != expected or tuple(read_word(address, self._blocks) for address in link_addresses) != links:
            self._needs_reconnect = True
            raise DspError("dynamics_unverified", CHANNELS[index])
        return "verified", actual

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
        slot_type = MiniPresetSlot if self.firmware in MINI_FIRMWARE else PresetSlot
        return slot_type(number, flags[index] == 0xFF, reply[5:])

    def _read_active_slot(self) -> int:
        self._discard_tcp_replies()
        count = slot_count(self.firmware)
        return self._query(0x14, matches=lambda data: len(data) == 5 and data[4] <= count, retry=False)[4]

    def read_mini_settings(self) -> MiniSettings:
        if self.firmware not in MINI_FIRMWARE or not self.link.usb:
            raise DspError("read_only")
        blocks = self._read_blocks(range(MINI_LAST_BLOCK + 1))
        state = decode_mini_settings(b"".join(blocks.values()))
        # Meter LIMIT indications use the compressor ratios from this same snapshot.
        self._blocks.update(blocks)
        return state

    def read_mini_presets(self) -> PresetDirectory:
        if self.firmware not in MINI_FIRMWARE or not self.link.usb:
            raise DspError("read_only")
        return self.read_presets()

    def read_presets(self) -> PresetDirectory:
        if self._needs_reconnect:
            raise DspError("reconnect_required")
        if not self.presets_supported:
            raise DspError("read_only")
        directory = self._read_preset_directory()
        if self.link.usb:
            self.active_preset = directory.active
        return directory

    def _read_active_name(self) -> bytes:
        block = self._read_blocks((0,))[0]
        return block[ACTIVE_PRESET_NAME_OFFSET:ACTIVE_PRESET_NAME_OFFSET + PRESET_NAME_SIZE]

    def _read_preset_directory(self) -> PresetDirectory:
        try:
            slot = self._read_active_slot()
            name = self._read_active_name()
            flags = self._read_preset_flags()
            slots = tuple(self._read_preset_slot(index + 1, flags) for index in range(len(flags)))
            final_name = self._read_active_name()
            final_slot = self._read_active_slot()
        except InterruptedError:
            raise
        except (DspError, OSError):
            self._needs_reconnect = True
            raise
        if final_slot != slot or final_name != name:
            raise DspError("preset_changed")
        return PresetDirectory(self._active_preset_from_name(slot, name), (FACTORY_PRESET, *slots))

    def _active_preset_from_name(self, slot: int, raw_name: bytes) -> ActivePreset:
        name = mini_name(raw_name).rstrip(" ") if self.firmware in MINI_FIRMWARE else decode_label(raw_name)
        return ActivePreset(slot, name, raw_name)

    def _preset_configuration_blocks(self) -> range:
        if self.firmware in MINI_FIRMWARE:
            return range(MINI_LAST_BLOCK + 1)
        profile = COMPACT_METER_LAYOUTS.get(self.firmware) or PROFILES.get(self.firmware, CLASSIC_PROFILE)
        return range(profile.block_count)

    def _check_preset_operation(self, baseline: PresetSlot, minimum: int) -> None:
        if self._needs_reconnect:
            raise DspError("reconnect_required")
        if not self.presets_supported:
            raise DspError("read_only")
        if self._needs_meter_after_preset:
            raise DspError("preset_waiting_for_meter")
        if (not isinstance(baseline, PresetSlot) or type(baseline.number) is not int
                or not minimum <= baseline.number <= slot_count(self.firmware)):
            raise DspError("invalid_preset_slot")

    def _read_store_target(self, number: int) -> PresetSlot:
        return self._read_preset_slot(number, self._read_preset_flags())

    def _matches_reviewed_active(self, reviewed: ActivePreset, *, pending_name: bytes | None = None) -> bool:
        if self._read_active_slot() != reviewed.slot:
            return False
        name = self._read_active_name()
        matches = name == reviewed.raw_name if reviewed.raw_name is not None else decode_label(name) == reviewed.name
        # Naming may update the active label immediately or leave it pending until flash.
        if pending_name is not None and name.rstrip(b" \x00") == pending_name.rstrip(b" \x00"):
            matches = True
        return matches and self._read_active_slot() == reviewed.slot

    def _preflight_preset(self, baseline: PresetSlot, reviewed_active: ActivePreset | None) -> tuple[PresetSlot, bool]:
        try:
            current = self._read_store_target(baseline.number) if baseline.number else FACTORY_PRESET
            matches = current == baseline and (reviewed_active is None or self._matches_reviewed_active(reviewed_active))
            return current, matches
        except InterruptedError:
            raise
        except (DspError, OSError) as exc:
            self._needs_reconnect = True
            raise DspError("reconnect_required") from exc

    def _finish_preset_operation(self) -> None:
        self._prepare_write()
        self._query(0x12, reply_command=0x01, matches=lambda data: len(data) == 4, retry=False,
                    usb_preset_write=self.link.usb)

    def recall_preset(
        self, baseline: PresetSlot, *, reviewed_active: ActivePreset | None = None,
    ) -> tuple[Literal["verified", "stale"], PresetSlot]:
        self._check_preset_operation(baseline, 0)
        if not baseline.occupied:
            raise DspError("preset_empty")
        current, matches = self._preflight_preset(baseline, reviewed_active)
        if not matches:
            return "stale", current

        self._prepare_write()
        mini = self.firmware in MINI_FIRMWARE
        try:
            self._query(0x20, (current.number,), reply_command=0x01, matches=lambda data: len(data) == 4,
                        retry=False, timeout=PRESET_ACK_TIMEOUT, usb_preset_write=self.link.usb)
            if self._read_active_slot() != current.number:
                raise DspError("invalid_preset_slot")
            blocks = self._read_blocks(self._preset_configuration_blocks())
            start = ACTIVE_PRESET_NAME_OFFSET
            end = start + PRESET_NAME_SIZE
            expected_name = current.raw_name.rstrip(b" \x00")
            if blocks[0][start:end].rstrip(b" \x00") != expected_name:
                raise DspError("invalid_preset_name")
            if mini:
                self._finish_preset_operation()
            if not self.meter_only:
                settings = decode_settings(self.firmware, blocks, include_timing=True)
                if any(None in (row.gain_db, row.muted, row.delay_ms, row.polarity_inverted) for row in settings):
                    raise DspError("invalid_preset_settings")
            # Recheck both when another controller might have changed the preset during the dump.
            if self._read_active_name().rstrip(b" \x00") != expected_name:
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
        if not self.meter_only:
            self.settings = settings
            self.channel_name_records = read_channel_name_records(self.firmware, blocks)
            self.fir_modes = self._decode_fir_modes()
        self._test_tone = None
        self.active_preset = self._active_preset_from_name(current.number, blocks[0][start:end])
        self._needs_meter_after_preset = True
        return "verified", current

    def store_preset(
        self, baseline: PresetSlot, name: str, *, overwrite: bool, reviewed_active: ActivePreset | None = None,
    ) -> tuple[Literal["verified", "stale"], PresetSlot]:
        self._check_preset_operation(baseline, 1)
        if type(overwrite) is not bool or overwrite != baseline.occupied:
            raise DspError("confirm_preset_overwrite")
        raw_name = encode_preset_name(name)
        current, matches = self._preflight_preset(baseline, reviewed_active)
        if not matches:
            return "stale", current

        fir = self.firmware == FIR_FIRMWARE
        usb = self.link.usb

        self._prepare_write()
        try:
            name_ack = self._query(0x26, tuple(raw_name), reply_command=0x01, retry=False,
                                   usb_preset_write=usb)
            if len(name_ack) == 4:
                # FIR408 V0113P may send a bare name ACK. Verify the change before flash.
                if usb and (not fir or self._read_active_name() != raw_name):
                    raise DspError("invalid_stored_preset")
            else:
                if (not (fir or usb) or len(name_ack) != 5 + PRESET_NAME_SIZE
                        or name_ack[4] > slot_count(self.firmware) or name_ack[5:] != raw_name):
                    raise DspError("invalid_stored_preset")
                # Naming applies to the working preset, before the destination is sent.
                active_slot = reviewed_active.slot if reviewed_active is not None else self._read_active_slot()
                if name_ack[4] != active_slot:
                    raise DspError("preset_changed_after_naming")
            # Separate the identical write ACKs with a correlated directory read.
            if self._read_store_target(current.number) != baseline:
                raise DspError("preset_slot_changed_after_naming")
            if reviewed_active is not None and not self._matches_reviewed_active(reviewed_active, pending_name=raw_name):
                raise DspError("preset_changed_after_naming")
            self._prepare_write()
            self._query(0x21, (current.number,), reply_command=0x01, matches=lambda data: len(data) == 4,
                        timeout=PRESET_ACK_TIMEOUT, retry=False, usb_preset_write=usb)
            self._finish_preset_operation()
            stored = self._read_store_target(current.number)
            expected = raw_name.rstrip(b" ")
            if not stored.occupied or stored.raw_name.rstrip(b" \x00") != expected:
                raise DspError("invalid_stored_preset")
            if usb and self._read_active_slot() != current.number:
                raise DspError("invalid_stored_preset")
            active = self._read_blocks(self._preset_configuration_blocks() if usb else (0,))
            start = ACTIVE_PRESET_NAME_OFFSET
            active_name = active[0][start:start + PRESET_NAME_SIZE]
            if usb and self._read_active_name() != active_name:
                raise DspError("invalid_stored_preset")
            active_slot = self._read_active_slot()
            if (fir or usb) and (active_slot != current.number or active_name.rstrip(b" \x00") != expected):
                raise DspError("invalid_stored_preset")
        except InterruptedError:
            self._needs_reconnect = True
            raise
        except (DspError, OSError) as exc:
            self._needs_reconnect = True
            raise DspError("store_unverified", current.label) from exc

        if usb:
            self._blocks = active
        self.active_preset = self._active_preset_from_name(active_slot, active_name)
        self._needs_meter_after_preset = True
        return "verified", stored

    def _check_matrix_edit(self, index: int, baseline: MatrixRow) -> None:
        compact = supports_compact_matrix(self.firmware) and not self.link.usb
        self._check_channel(index, editing=True, compact_edit=compact)
        if index not in matrix_output_indices(self.firmware):
            raise DspError("invalid_matrix_output")
        if (not isinstance(baseline, MatrixRow) or baseline.mask is None
                or len(baseline.gains_raw) != matrix_input_count(self.firmware)
                or any(gain > 280 for gain in baseline.gains_raw) or (compact and baseline.revision is None)):
            raise DspError("unknown_setting", CHANNELS[index])

    def set_route(
        self, index: int, mask: int, baseline: MatrixRow,
    ) -> tuple[Literal["verified", "stale", "mismatch"], MatrixRow | None]:
        self._check_matrix_edit(index, baseline)
        if type(mask) is not int or not 0 <= mask < (1 << matrix_input_count(self.firmware)):
            raise DspError("invalid_route_mask")
        return self._apply_matrix(index, 0x3A, (mask,), baseline, replace(baseline, mask=mask))

    def set_matrix_gain(
        self, index: int, input_index: int, db: float, baseline: MatrixRow,
    ) -> tuple[Literal["verified", "stale", "mismatch"], MatrixRow | None]:
        self._check_matrix_edit(index, baseline)
        if type(input_index) is not int or not 0 <= input_index < matrix_input_count(self.firmware):
            raise DspError("invalid_matrix_input")
        raw = matrix_gain_word(self.firmware, db)
        gains = list(baseline.gains_raw)
        gains[input_index] = raw
        args = (input_index, *raw.to_bytes(2, "little"))
        return self._apply_matrix(index, 0x41, args, baseline, replace(baseline, gains_raw=tuple(gains)))

    def _apply_matrix(
        self, index: int, command: int, args: tuple[int, ...], baseline: MatrixRow, target: MatrixRow,
    ) -> tuple[Literal["verified", "stale", "mismatch"], MatrixRow | None]:
        compact = supports_compact_matrix(self.firmware)
        link_addresses = compact_crossover_link_addresses(self.firmware, index) if compact else ()
        links_blocks = (address // BLOCK_SIZE for address in link_addresses)
        blocks = tuple(dict.fromkeys((*matrix_blocks(self.firmware, index), *links_blocks)))
        try:
            before_blocks = self._read_blocks(blocks)
            before = decode_matrix_row(self.firmware, index, before_blocks)
            links = tuple(read_word(address, before_blocks) for address in link_addresses)
            if None in links:
                raise DspError("invalid_block")
        except InterruptedError:
            raise
        except (DspError, OSError) as exc:
            self._needs_reconnect = True
            raise DspError("reconnect_required", CHANNELS[index]) from exc
        if before != baseline:
            return "stale", before
        # The compact routing handlers ignore link ownership. Verify the link words alongside the row.
        self._write_and_refresh(index, command, args, blocks, selector=index - 2 if compact else None)
        actual = decode_matrix_row(self.firmware, index, self._blocks)
        if compact:
            expected = pack("<3H", target.mask, *target.gains_raw)
            if (actual is None or actual.revision != expected
                    or tuple(read_word(address, self._blocks) for address in link_addresses) != links):
                self._needs_reconnect = True
                raise DspError("matrix_unverified", CHANNELS[index])
            return "verified", actual
        return ("verified" if actual == target else "mismatch"), actual

    def set_peq(
        self, index: int, band: int, values: PeqValues, baseline: PeqBand,
    ) -> tuple[Literal["verified", "stale", "mismatch"], PeqBand | None]:
        compact = supports_compact_peq(self.firmware) and not self.link.usb
        self._check_channel(index, editing=True, compact_edit=compact, usb_edit=self.usb_processing_edits)
        if compact and index not in meter_channel_indices(self.firmware):
            raise DspError("invalid_channel")
        if type(band) is not int or not 0 <= band < peq_band_count(index):
            raise DspError("invalid_peq_band")
        if not isinstance(baseline, PeqBand):
            raise DspError("unknown_setting", CHANNELS[index])
        target = encode_peq_band(values, baseline)
        if compact:
            return self._set_compact_peq(index, band, target, baseline)
        link_addresses = channel_link_addresses(self.firmware, index)
        blocks = tuple(dict.fromkeys((*peq_blocks(self.firmware, index, band),
                                      *(address // BLOCK_SIZE for address in link_addresses))))
        try:
            before_blocks = self._read_blocks(blocks)
            before = decode_peq_band(self.firmware, index, band, before_blocks)
        except InterruptedError:
            raise
        except (DspError, OSError) as exc:
            self._needs_reconnect = True
            raise DspError("reconnect_required", CHANNELS[index]) from exc
        if before != baseline:
            return "stale", before
        links = tuple(read_word(address, before_blocks) for address in link_addresses)
        if not is_independent_link_target(links, index):
            raise DspError("peq_linked", CHANNELS[index])
        self._write_and_refresh(index, 0x33, target.write_args(band), blocks)
        actual = decode_peq_band(self.firmware, index, band, self._blocks)
        expected = expected_peq_blocks(self.firmware, index, band, actual or target, before_blocks)
        if (actual is None or any(self._blocks[key] != record for key, record in expected.items()) or
                tuple(read_word(address, self._blocks) for address in link_addresses) != links):
            self._needs_reconnect = True
            raise DspError("peq_unverified", CHANNELS[index])
        return ("verified" if actual == target else "mismatch"), actual

    def _set_compact_peq(self, index: int, band: int, target: PeqBand, baseline: PeqBand):
        firmware = self.firmware
        link_addresses = compact_crossover_link_addresses(firmware, index)
        blocks = tuple(dict.fromkeys((*peq_blocks(firmware, index), *(link // BLOCK_SIZE for link in link_addresses))))
        try:
            before_blocks = self._read_blocks(blocks)
        except InterruptedError:
            raise
        except (DspError, OSError) as exc:
            self._needs_reconnect = True
            raise DspError("reconnect_required", CHANNELS[index]) from exc
        band_before = decode_peq_band(firmware, index, band, before_blocks)
        if band_before != baseline:
            return "stale", band_before
        state = compact_peq_state(firmware, index, before_blocks)
        if state is None:
            raise DspError("unknown_setting", CHANNELS[index])
        links = tuple(read_word(link, before_blocks) for link in link_addresses)
        if not is_independent_link_target(links, index):
            raise DspError("peq_linked", CHANNELS[index])

        expected = compact_peq_expected(state, band, target)
        selector = index - 2 if index >= FIRST_OUTPUT else index
        self._write_and_refresh(index, 0x33, target.write_args(band), blocks, selector=selector)
        if (compact_peq_state(firmware, index, self._blocks) != expected
                or tuple(read_word(link, self._blocks) for link in link_addresses) != links):
            self._needs_reconnect = True
            raise DspError("peq_unverified", CHANNELS[index])
        return "verified", decode_peq_band(firmware, index, band, self._blocks)

    def _apply_compact_scalar(
        self, index: int, command: int, raw: int, reviewed: Settings | None,
    ) -> bool:
        if index not in meter_channel_indices(self.firmware):
            raise DspError("invalid_channel")
        field = {0x34: "gain_db", 0x35: "muted", 0x38: "delay_ms"}[command]
        if getattr(self.settings[index], field) is None:
            raise DspError("unknown_setting", CHANNELS[index])

        mute = command == 0x35
        output = index >= FIRST_OUTPUT
        address = compact_mute_address(self.firmware) if mute else compact_gain_address(index)
        size = 4 if mute else 6
        offset = (2 * output) if mute else DELAY_OFFSET if command == 0x38 else 0
        link_addresses = compact_crossover_link_addresses(self.firmware, index)
        blocks = tuple(dict.fromkeys((address // BLOCK_SIZE, (address + size - 1) // BLOCK_SIZE,
                                      *(link // BLOCK_SIZE for link in link_addresses))))
        baseline = _read_field(address, size, self._blocks)
        try:
            self._refresh_blocks(blocks)
        except InterruptedError:
            raise
        except (DspError, OSError) as exc:
            self._needs_reconnect = True
            raise DspError("reconnect_required", CHANNELS[index]) from exc
        before = _read_field(address, size, self._blocks)
        if (before is None or before != baseline
                or reviewed is not None and getattr(self.settings[index], field) != getattr(reviewed, field)):
            raise DspError("scalar_changed", CHANNELS[index])
        links = tuple(read_word(link, self._blocks) for link in link_addresses)
        if not is_independent_link_target(links, index):
            raise DspError("scalar_linked", CHANNELS[index])

        expected = bytearray(before)
        if mute:
            bit = 1 << (index - FIRST_OUTPUT if output else index)
            mask = int.from_bytes(before[offset:offset + 2], "little")
            stored = mask | bit if raw else mask & ~bit
            args = (raw,)
        else:
            stored = raw
            args = tuple(raw.to_bytes(2, "little"))
        expected[offset:offset + 2] = stored.to_bytes(2, "little")
        selector = index - 2 if output else index
        self._write_and_refresh(index, command, args, blocks, selector=selector)
        if (_read_field(address, size, self._blocks) != expected
                or tuple(read_word(link, self._blocks) for link in link_addresses) != links):
            self._needs_reconnect = True
            raise DspError("scalar_unverified", CHANNELS[index])
        return True

    def _apply_channel_scalar(
        self, index: int, command: int, raw: int, field: str, reviewed: Settings | None,
    ) -> bool:
        baseline = getattr(reviewed if reviewed is not None else self.settings[index], field)
        if baseline is None:
            raise DspError("unknown_setting", CHANNELS[index])
        profile = PROFILES[self.firmware]
        if command == 0x35:
            address = MUTE_BLOCK * BLOCK_SIZE + profile.mute_offsets[index >= FIRST_OUTPUT]
        else:
            offset = {0x34: 0, 0x36: POLARITY_OFFSET, 0x38: DELAY_OFFSET}[command]
            address = profile.gain_addresses[index] + offset
        block, offset = divmod(address, BLOCK_SIZE)
        args = tuple(raw.to_bytes(1 if command in (0x35, 0x36) else 2, "little"))
        blocks = tuple(dict.fromkeys((block, *FIR_LINK_LAYOUT.mask_blocks))) if self.fir_usb_channel_edits else (block,)
        if self.fir_usb_channel_edits or reviewed is not None:
            try:
                self._refresh_blocks(blocks)
            except InterruptedError:
                raise
            except (DspError, OSError) as exc:
                self._needs_reconnect = True
                raise DspError("reconnect_required", CHANNELS[index]) from exc
            if getattr(self.settings[index], field) != baseline:
                raise DspError("scalar_changed", CHANNELS[index])

        if self.fir_usb_channel_edits:
            groups = FIR_LINK_LAYOUT.groups(FIR_LINK_LAYOUT.masks(self._blocks))
            if None in groups or groups[index].members != (index,):
                raise DspError("scalar_linked", CHANNELS[index])
            expected = {key: self._blocks[key] for key in blocks}
            target = bytearray(expected[block])
            if command == 0x35:
                bit = 1 << (index if index < FIRST_OUTPUT else index - FIRST_OUTPUT)
                target[offset] = target[offset] | bit if raw else target[offset] & ~bit
            else:
                target[offset:offset + 2] = raw.to_bytes(2, "little")
            expected[block] = bytes(target)
            self._write_and_refresh(index, command, args, blocks)
            if any(self._blocks[key] != payload for key, payload in expected.items()):
                self._needs_reconnect = True
                raise DspError("scalar_unverified", CHANNELS[index])
            return True

        self._write_and_refresh(index, command, args, (block,))
        if command == 0x35:
            return self.settings[index].muted == bool(raw)
        return read_word(address, self._blocks) == raw

    def _read_blocks(self, blocks: range | tuple[int, ...]) -> dict[int, bytes]:
        self._check_cancelled()
        fresh = {}
        for block in blocks:
            self._discard_tcp_replies()
            fresh[block] = self._read_block(block)
        return fresh

    def _read_dynamics_blocks(self, blocks: tuple[int, ...]) -> dict[int, bytes]:
        fresh = self._read_blocks(blocks)
        if self.firmware in (CLASSIC_FIRMWARE, CLASSIC_READ_ONLY_FIRMWARE) or self.compact_dynamics:
            self._blocks.update(fresh)
        return fresh

    def _refresh_blocks(self, blocks: range | tuple[int, ...]) -> None:
        self._blocks.update(self._read_blocks(blocks))
        if self.compact_scalars:
            self.settings = decode_compact_scalars(self.firmware, self._blocks)
        elif not self.meter_only:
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
        *, selector: int | None = None,
    ) -> None:
        link_addresses = ()
        if self.usb_processing_edits and command in (0x30, 0x3E, 0x3F):
            # PEQ, scalars, crossovers and FIR modes include link checks in their own readback.
            link_addresses = channel_link_addresses(self.firmware, index)
            link_blocks = tuple(dict.fromkeys(address // BLOCK_SIZE for address in link_addresses))
            try:
                snapshot = self._read_blocks(link_blocks)
            except InterruptedError:
                raise
            except (DspError, OSError) as exc:
                self._needs_reconnect = True
                raise DspError("reconnect_required", CHANNELS[index]) from exc
            links = tuple(read_word(address, snapshot) for address in link_addresses)
            if not is_independent_link_target(links, index):
                raise DspError("dynamics_linked", CHANNELS[index])
            blocks = tuple(dict.fromkeys((*blocks, *link_blocks)))

        self._prepare_write()
        try:
            self._query(command, (index if selector is None else selector, *args), reply_command=0x01,
                        matches=lambda data: len(data) == 4, compact_edit=selector is not None,
                        usb_edit=self.usb_processing_edits)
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
        if link_addresses and tuple(read_word(address, self._blocks) for address in link_addresses) != links:
            self._needs_reconnect = True
            raise DspError("dynamics_unverified", CHANNELS[index])
