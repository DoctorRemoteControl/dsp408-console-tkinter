"""DSP frame validation and firmware-specific channel data."""

from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal
from math import log, log10
from struct import unpack
from typing import Literal

CHANNELS = ("InA", "InB", "InC", "InD", *(f"Out{i}" for i in range(1, 9)))
START = b"\x10\x02"
END = b"\x10\x03"
BLOCK_SIZE = 50
MUTE_BLOCK = 0x1C
CHANNEL_NAME_SIZE = 8
ACTIVE_PRESET_NAME_OFFSET = 2
PRESET_NAME_SIZE = 14
POLARITY_OFFSET = 2
DELAY_OFFSET = 4
DELAY_STEPS_PER_MS = 96
DELAY_RAW_MAX = 680 * DELAY_STEPS_PER_MS
FIR_FIRMWARE = "FIR408 V0113P"
FIR_LINK_READ_ONLY_FIRMWARE = "FIR408 V0115P"
CLASSIC_FIRMWARE = "DSP408 V0104"
CLASSIC_READ_ONLY_FIRMWARE = "DSP408 V0104P"
MINI_FIRMWARE = ("4x4MINI V010", "4x4MINIPRO V010")
MINI_CHANNEL_COUNT = 8
MINI_RATIO_ADDRESSES = (170, 244, 318, 392)
MINI_METER_BLOCKS = tuple(address // BLOCK_SIZE for address in MINI_RATIO_ADDRESSES)
MINI_LAST_BLOCK = 9
FIRST_OUTPUT = 4
CLASSIC_OUTPUT_COMPRESSOR_ADDRESS = 654
CLASSIC_OUTPUT_LIMITER_ADDRESS = 664
CLASSIC_OUTPUT_RECORD_STRIDE = 104
CLASSIC_LIMITER_THRESHOLD_OFFSET = 6
COMPACT_OUTPUT_COMPRESSOR_ADDRESS = 370
COMPACT_OUTPUT_RECORD_STRIDE = 100
COMPACT_LIMITER_THRESHOLD_OFFSET = 16
COMPACT_OUTPUT_DYNAMICS_SIZE = 18
CLASSIC_LIMITER_BYPASS_THRESHOLD = 220
CLASSIC_INPUT_CLIP_WORD = 0x3F353B00
CLASSIC_OUTPUT_CLIP_WORD = 0x3FB4CE00
# Last observed OFF and first observed ON sample for each V0113P front-panel CLIP LED.
FIR_V0113P_CLIP_BOUNDS = (
    ((0x3F34F100, 0x3F35A000), (0x3F34F100, 0x3F364300))
    + ((0x3F343100, 0x3F35A000),) * 2
    + ((0x3FAFE800, 0x3FBB9400),) * 6
    + ((0x3FB04E00, 0x3FBC6700), (0x3FB05400, 0x3FBC9200))
)
FirMode = Literal["iir", "fir"]
FIR_MODES: tuple[FirMode, FirMode] = ("iir", "fir")
CROSSOVER_Q_MAX = 36
CROSSOVER_MIN_HZ = 19.686266
CROSSOVER_MAX_HZ = 20160
CROSSOVER_FREQUENCY_STEP = 1.023373891996775
CROSSOVER_MODES = (
    "BYPASS", "BW6", "BS6", "BW12", "BS12", "LR12", "BW18", "BS18", "BW24", "BS24", "LR24",
    "BW30", "BS30", "BW36", "BS36", "LR36", "BW42", "BS42", "BW48", "BS48", "LR48",
)


class DspError(RuntimeError):
    def __init__(self, code: str, detail: str = ""):
        super().__init__(code, detail)
        self.code = code
        self.detail = detail


@dataclass(frozen=True)
class Profile:
    gain_addresses: tuple[int, ...]
    name_addresses: tuple[int, ...]
    mute_offsets: tuple[int, int]
    mute_width: int
    block_count: int
    last_block_size: int
    meter_size: int


CLASSIC_PROFILE = Profile(
    (148, 288, 428, 568, 672, 776, 880, 984, 1088, 1192, 1296, 1400),
    (16, 156, 296, 436, 576, 680, 784, 888, 992, 1096, 1200, 1304),
    (8, 10), 2, 29, 48, 42,
)
FIR_PROFILE = Profile(
    (146, 284, 422, 560, 668, 776, 884, 992, 1100, 1208, 1316, 1424),
    (16, 154, 292, 430, 568, 676, 784, 892, 1000, 1108, 1216, 1324),
    (32, 34), 1, 32, 6, 46,
)

PROFILES = {
    CLASSIC_FIRMWARE: CLASSIC_PROFILE,
    FIR_FIRMWARE: FIR_PROFILE,
    FIR_LINK_READ_ONLY_FIRMWARE: FIR_PROFILE,
}


@dataclass(frozen=True)
class CompactMeterLayout:
    output_count: int
    block_count: int
    last_block_size: int
    test_tone_offset: int


_DSP204_METER_LAYOUT = CompactMeterLayout(4, 15, 24, 12)
_DSP206_METER_LAYOUT = CompactMeterLayout(6, 19, 28, 16)
COMPACT_METER_LAYOUTS = {
    "DSP204 V0104": _DSP204_METER_LAYOUT,
    "DSP204 V0104P": _DSP204_METER_LAYOUT,
    "DSP206 V0104": _DSP206_METER_LAYOUT,
    "DSP206 V0104P": _DSP206_METER_LAYOUT,
}
CHANNEL_LINK_FIRMWARES = (CLASSIC_FIRMWARE, CLASSIC_READ_ONLY_FIRMWARE, FIR_FIRMWARE,
                          FIR_LINK_READ_ONLY_FIRMWARE, *COMPACT_METER_LAYOUTS)


@dataclass(frozen=True)
class ActivePreset:
    slot: int | None
    name: str | None
    raw_name: bytes | None = None


@dataclass(frozen=True)
class Settings:
    gain_db: float | None
    muted: bool | None
    delay_ms: float | None = None
    polarity_inverted: bool | None = None


@dataclass(frozen=True)
class CrossoverPass:
    frequency_raw: int
    mode: int
    q_raw: int | None

    @property
    def frequency_hz(self) -> float:
        return frequency_hz(self.frequency_raw)

    @property
    def writable(self) -> bool:
        return self.q_raw is None or self.q_raw <= CROSSOVER_Q_MAX


CrossoverPair = tuple[CrossoverPass, CrossoverPass]


@dataclass(frozen=True)
class CrossoverEdit:
    selected_pass: int
    frequency_hz: float
    mode: int
    baseline: CrossoverPair


@dataclass(frozen=True)
class LinkGroup:
    owner: int
    members: tuple[int, ...]


@dataclass(frozen=True)
class Meter:
    level_db: float | None
    clip: bool | None = None
    limiter: bool | None = None
    compressor: bool | None = None
    panel_limit: bool | None = None
    output_dynamics_raw: bool | None = None
    editor_level_db: float | None = None


def checksum(data: bytes) -> int:
    value = 0
    for byte in data:
        value ^= byte
    return value


def encode_frame(payload: bytes) -> bytes:
    frame = START + payload + END
    return frame + bytes([checksum(frame)])


def decode_frame(frame: bytes) -> bytes | None:
    if (
        len(frame) >= 9 and frame.startswith(START) and len(frame) == frame[4] + 8
        and frame[-3:-1] == END and checksum(frame) == 0
    ):
        return frame[2:-3]
    return None


class FrameDecoder:
    def __init__(self, *, strict: bool = False):
        self.pending = b""
        self.strict = strict

    def feed(self, chunk: bytes) -> list[bytes]:
        self.pending += chunk
        frames = []
        while self.pending:
            start = self.pending.find(START)
            if start < 0:
                self.pending = b"\x10" if self.pending.endswith(b"\x10") else b""
                break
            self.pending = self.pending[start:]
            if len(self.pending) < 5 or len(self.pending) < self.pending[4] + 8:
                break
            end = self.pending[4] + 8
            frame = self.pending[:end]
            payload = decode_frame(frame)
            if payload is None:
                if self.strict:
                    raise DspError("invalid_frame")
                if frame[-3:-1] != END:
                    self.pending = self.pending[1:]
                    continue
            else:
                frames.append(payload)
            self.pending = self.pending[end:]
        return frames


def is_reply(data: bytes, command: int) -> bool:
    return (len(data) >= 4 and data[:2] == b"\x01\x00"
            and data[2] == len(data) - 3 and data[3] == command)


def identify(data: bytes) -> str:
    firmware = data.decode("latin-1").lstrip(" ").rstrip(" \x00")
    if not is_meter_only_firmware(firmware) and firmware not in PROFILES:
        raise DspError("unsupported_firmware")
    return firmware


def is_meter_only_firmware(firmware: str) -> bool:
    return (firmware in (CLASSIC_READ_ONLY_FIRMWARE, FIR_LINK_READ_ONLY_FIRMWARE)
            or firmware in COMPACT_METER_LAYOUTS or firmware in MINI_FIRMWARE)


def uses_classic_meters(firmware: str) -> bool:
    return firmware in (CLASSIC_FIRMWARE, CLASSIC_READ_ONLY_FIRMWARE) or firmware in COMPACT_METER_LAYOUTS


def meter_channel_indices(firmware: str) -> tuple[int, ...]:
    compact = COMPACT_METER_LAYOUTS.get(firmware)
    if compact is not None:
        return (0, 1, *range(FIRST_OUTPUT, FIRST_OUTPUT + compact.output_count))
    count = MINI_CHANNEL_COUNT if firmware in MINI_FIRMWARE else len(CHANNELS)
    return tuple(range(count))


def channel_scalar_blocks(firmware: str) -> tuple[int, ...]:
    # Gain, polarity, and delay are consecutive 16-bit words.
    blocks = {MUTE_BLOCK}
    for address in PROFILES[firmware].gain_addresses:
        blocks.update((address // BLOCK_SIZE, (address + DELAY_OFFSET + 1) // BLOCK_SIZE))
    return tuple(sorted(blocks))


def required_blocks(firmware: str) -> tuple[int, ...]:
    blocks = {*channel_scalar_blocks(firmware), *crossover_blocks(firmware)}
    if firmware == CLASSIC_FIRMWARE:
        blocks.update(classic_meter_blocks())
    return tuple(sorted(blocks))


def _read_field(address: int, size: int, blocks: dict[int, bytes]) -> bytes | None:
    block, offset = divmod(address, BLOCK_SIZE)
    first_size = min(size, BLOCK_SIZE - offset)
    record = blocks.get(block, b"")[offset:offset + first_size]
    if len(record) != first_size:
        return None
    if first_size < size:
        record += blocks.get(block + 1, b"")[:size - first_size]
    return record if len(record) == size else None


def _read_label(address: int, size: int, blocks: dict[int, bytes]) -> str | None:
    record = _read_field(address, size, blocks)
    return decode_label(record) if record is not None else None


def decode_label(record: bytes) -> str | None:
    trimmed = record.rstrip(b" \x00")
    return "".join(chr(byte) if 0x20 <= byte <= 0x7E else "?" for byte in trimmed) or None


def read_channel_name_records(firmware: str, blocks: dict[int, bytes]) -> tuple[bytes | None, ...]:
    return tuple(_read_field(address, CHANNEL_NAME_SIZE, blocks) for address in PROFILES[firmware].name_addresses)


def decode_channel_names(firmware: str, blocks: dict[int, bytes]) -> tuple[str | None, ...]:
    return tuple(decode_label(record) if record is not None else None
                 for record in read_channel_name_records(firmware, blocks))


def encode_channel_name(name: str) -> bytes:
    if not isinstance(name, str) or len(name) > CHANNEL_NAME_SIZE or any(not " " <= char <= "~" for char in name):
        raise DspError("invalid_channel_name")
    return name.encode("ascii").ljust(CHANNEL_NAME_SIZE, b"\x00")


def decode_active_preset_name(blocks: dict[int, bytes]) -> str | None:
    return _read_label(ACTIVE_PRESET_NAME_OFFSET, PRESET_NAME_SIZE, blocks)


def fir_mode_address(firmware: str, index: int) -> int | None:
    if firmware == FIR_FIRMWARE and FIRST_OUTPUT <= index < len(CHANNELS):
        return 586 + 108 * (index - FIRST_OUTPUT)
    return None


def decode_fir_mode(address: int | None, blocks: dict[int, bytes]) -> FirMode | None:
    record = _read_field(address, 1, blocks) if address is not None else None
    return FIR_MODES[record[0]] if record is not None and record[0] < len(FIR_MODES) else None


def supports_compact_crossover(firmware: str) -> bool:
    return firmware in COMPACT_METER_LAYOUTS


def supports_compact_scalars(firmware: str) -> bool:
    return firmware in COMPACT_METER_LAYOUTS


def compact_gain_address(channel: int) -> int:
    return 148 + 140 * channel if channel < FIRST_OUTPUT else 388 + 100 * (channel - FIRST_OUTPUT)


def compact_mute_address(firmware: str) -> int:
    return 696 if COMPACT_METER_LAYOUTS[firmware].output_count == 4 else 896


def compact_scalar_blocks(firmware: str) -> tuple[int, ...]:
    addresses = [compact_mute_address(firmware)]
    for index in meter_channel_indices(firmware):
        address = compact_gain_address(index)
        addresses.extend((address, address + DELAY_OFFSET + 1))
    return tuple(sorted({address // BLOCK_SIZE for address in addresses}))


def decode_compact_scalars(firmware: str, blocks: dict[int, bytes]) -> tuple[Settings, ...]:
    settings = [Settings(None, None)] * len(CHANNELS)
    for index in meter_channel_indices(firmware):
        address = compact_gain_address(index)
        output = index >= FIRST_OUTPUT
        mute_bit = 1 << (index - FIRST_OUTPUT if output else index)
        gain = read_word(address, blocks)
        delay = read_word(address + DELAY_OFFSET, blocks)
        mask = read_word(compact_mute_address(firmware) + 2 * output, blocks)
        settings[index] = Settings(
            gain_from_word(gain) if gain is not None and gain <= 400 else None,
            bool(mask & mute_bit) if mask is not None else None,
            delay / DELAY_STEPS_PER_MS if delay is not None and delay <= DELAY_RAW_MAX else None,
        )
    return tuple(settings)


def crossover_blocks(firmware: str) -> tuple[int, ...]:
    blocks = set()
    for index in meter_channel_indices(firmware):
        location = crossover_location(firmware, index)
        if location is not None:
            address, size = location
            blocks.update((address // BLOCK_SIZE, (address + size - 1) // BLOCK_SIZE))
    return tuple(sorted(blocks))


def compact_crossover_link_addresses(firmware: str, channel: int) -> tuple[int, ...]:
    if channel < FIRST_OUTPUT:
        return (154, 294)
    return tuple(394 + 100 * output for output in range(COMPACT_METER_LAYOUTS[firmware].output_count))


def crossover_link_addresses(firmware: str, channel: int) -> tuple[int, ...]:
    if firmware == CLASSIC_FIRMWARE or (firmware == FIR_FIRMWARE and channel >= FIRST_OUTPUT):
        return channel_link_addresses(firmware, channel)
    if supports_compact_crossover(firmware):
        return compact_crossover_link_addresses(firmware, channel)
    return ()


def channel_link_addresses(firmware: str, channel: int) -> tuple[int, ...]:
    if firmware in COMPACT_METER_LAYOUTS:
        return compact_crossover_link_addresses(firmware, channel)
    profile = CLASSIC_PROFILE if firmware == CLASSIC_READ_ONLY_FIRMWARE else PROFILES[firmware]
    gains = profile.gain_addresses
    bank = gains[:FIRST_OUTPUT] if channel < FIRST_OUTPUT else gains[FIRST_OUTPUT:]
    # The 16-bit link word follows the gain, polarity, and delay words.
    return tuple(address + 6 for address in bank)


def decode_link_bank(links: tuple[int | None, ...], first_channel: int) -> tuple[LinkGroup, ...] | None:
    # Owner words form a disjoint partition. Followers have zero and an earlier owner.
    covered = 0
    groups: dict[int, LinkGroup] = {}
    for index, mask in enumerate(links):
        bit = 1 << index
        if mask is None or mask >> len(links):
            return None
        if mask:
            if not mask & bit or mask & (bit - 1) or mask & covered:
                return None
            members = tuple(first_channel + member for member in range(len(links)) if mask & (1 << member))
            group = LinkGroup(first_channel + index, members)
            groups.update((member, group) for member in members)
            covered |= mask
        elif not covered & bit:
            return None
    return tuple(groups[first_channel + index] for index in range(len(links)))


def is_independent_link_target(links: tuple[int | None, ...], channel: int) -> bool:
    first_channel = 0 if channel < FIRST_OUTPUT else FIRST_OUTPUT
    groups = decode_link_bank(links, first_channel)
    return groups is not None and groups[channel - first_channel].members == (channel,)


def crossover_location(firmware: str, index: int) -> tuple[int, int] | None:
    if supports_compact_crossover(firmware):
        if index not in meter_channel_indices(firmware):
            return None
        address = 142 + 140 * index if index < FIRST_OUTPUT else 310 + 100 * (index - FIRST_OUTPUT)
        return address, 6
    if firmware == FIR_FIRMWARE:
        if index < FIRST_OUTPUT:
            return None
        return 588 + 108 * (index - FIRST_OUTPUT), 8
    if firmware not in (CLASSIC_FIRMWARE, CLASSIC_READ_ONLY_FIRMWARE):
        return None
    if index < FIRST_OUTPUT:
        return 142 + 140 * index, 6
    return 594 + 104 * (index - FIRST_OUTPUT), 6


def decode_crossover(location: tuple[int, int], blocks: dict[int, bytes]) -> CrossoverPair | None:
    record = _read_field(*location, blocks)
    if record is None:
        return None
    hp_frequency, lp_frequency, hp_mode, lp_mode = unpack("<HHBB", record[:6])
    if max(hp_frequency, lp_frequency) > 300 or max(hp_mode, lp_mode) >= len(CROSSOVER_MODES):
        return None
    hp_q, lp_q = record[6:] if len(record) == 8 else (None, None)
    return CrossoverPass(hp_frequency, hp_mode, hp_q), CrossoverPass(lp_frequency, lp_mode, lp_q)


def crossover_frequency_word(hz: float) -> int:
    if type(hz) not in (int, float) or not CROSSOVER_MIN_HZ <= hz <= CROSSOVER_MAX_HZ:
        raise DspError("invalid_crossover_frequency")
    position = 170 + log(hz / 1000) / log(CROSSOVER_FREQUENCY_STEP)
    index = int(position)
    return index + (position - index > 0.5)


def frequency_hz(raw: int) -> float:
    return 1000 * CROSSOVER_FREQUENCY_STEP ** (raw - 170)


def delay_word(ms: float) -> int:
    if type(ms) not in (int, float) or not 0 <= ms <= DELAY_RAW_MAX / DELAY_STEPS_PER_MS:
        raise DspError("invalid_delay")
    raw = int(ms * DELAY_STEPS_PER_MS)
    # Binary64 multiplication can round up before truncation. Keep exact device readbacks.
    return raw - 1 if ms < raw / DELAY_STEPS_PER_MS else raw


def gain_word(value: float) -> int:
    if type(value) not in (int, float) or not -60 <= value <= 12:
        raise DspError("invalid_gain")
    db = Decimal(str(value))
    raw = (db + 60) * 2 if db <= -20 else (db + 28) * 10
    return int(raw.to_integral_value(rounding=ROUND_HALF_UP))


def threshold_word(db: float) -> int:
    # The dynamics editors truncate the signed half-dB position before adding the wire bias.
    return int(db * 2) + 180


def gain_from_word(raw: int) -> float:
    return raw / 2 - 60 if raw <= 80 else (raw - 280) / 10


def read_word(address: int, blocks: dict[int, bytes]) -> int | None:
    record = _read_field(address, 2, blocks)
    return int.from_bytes(record, "little") if record is not None else None


def decode_settings(
    firmware: str, blocks: dict[int, bytes], *, include_timing: bool = False,
) -> tuple[Settings, ...]:
    profile = PROFILES[firmware]
    result = []
    mute_data = blocks.get(MUTE_BLOCK, b"")
    for index, address in enumerate(profile.gain_addresses):
        raw = read_word(address, blocks)
        gain = gain_from_word(raw) if raw is not None and raw <= 400 else None

        mute_offset = profile.mute_offsets[index >= 4]
        mute_bit = 1 << (index if index < 4 else index - 4)
        muted = None
        if len(mute_data) >= mute_offset + profile.mute_width:
            muted = bool(mute_data[mute_offset] & mute_bit)
        delay_ms = None
        inverted = None
        if include_timing:
            delay_word = read_word(address + DELAY_OFFSET, blocks)
            polarity_word = read_word(address + POLARITY_OFFSET, blocks)
            if delay_word is not None and delay_word <= DELAY_RAW_MAX:
                delay_ms = delay_word / DELAY_STEPS_PER_MS
            if polarity_word is not None and (firmware == CLASSIC_FIRMWARE or polarity_word <= 1):
                inverted = polarity_word != 0
        result.append(Settings(gain, muted, delay_ms, inverted))
    return tuple(result)


def compact_output_dynamics_address(channel: int) -> int:
    return COMPACT_OUTPUT_COMPRESSOR_ADDRESS + COMPACT_OUTPUT_RECORD_STRIDE * (channel - FIRST_OUTPUT)


def _classic_dynamics_addresses(firmware: str, channel: int) -> tuple[int, int]:
    output = channel - FIRST_OUTPUT
    if firmware in COMPACT_METER_LAYOUTS:
        ratio = compact_output_dynamics_address(channel)
        return ratio, ratio + COMPACT_LIMITER_THRESHOLD_OFFSET
    start = CLASSIC_OUTPUT_RECORD_STRIDE * output
    return (start + CLASSIC_OUTPUT_COMPRESSOR_ADDRESS,
            start + CLASSIC_OUTPUT_LIMITER_ADDRESS + CLASSIC_LIMITER_THRESHOLD_OFFSET)


def classic_meter_blocks(firmware: str = CLASSIC_FIRMWARE) -> tuple[int, ...]:
    blocks = set()
    for index in meter_channel_indices(firmware):
        if index < FIRST_OUTPUT:
            continue
        for address in _classic_dynamics_addresses(firmware, index):
            blocks.update((address // BLOCK_SIZE, (address + 1) // BLOCK_SIZE))
    return tuple(sorted(blocks))


def _classic_panel_limit(
    firmware: str, channel: int, compressor: bool, limiter: bool, blocks: dict[int, bytes],
) -> bool | None:
    ratio_address, threshold_address = _classic_dynamics_addresses(firmware, channel)
    ratio = read_word(ratio_address, blocks) if compressor else 0
    threshold = read_word(threshold_address, blocks) if limiter else CLASSIC_LIMITER_BYPASS_THRESHOLD
    if (ratio is not None and ratio != 0) or (threshold is not None and threshold != CLASSIC_LIMITER_BYPASS_THRESHOLD):
        return True
    if ratio is None or threshold is None:
        return None
    return False


def decode_mini_meters(
    data: bytes, blocks: dict[int, bytes],
) -> tuple[tuple[Meter, ...], tuple[bool | None, bool | None]]:
    if not is_reply(data, 0x40) or len(data) != 31:
        raise DspError("invalid_meter")
    meters = []
    for index in range(MINI_CHANNEL_COUNT):
        offset = 4 + index * 3
        low, high, fraction = data[offset:offset + 3]
        # The Mini editor treats FF FF FF as zero and all other words as unsigned Q27.
        raw = 0 if (low, high, fraction) == (255, 255, 255) else high << 24 | low << 16 | fraction << 8
        level = 20 * log10((raw + 1e-6) / (1 << 27))
        raw_activity = activity = None
        if index >= FIRST_OUTPUT:
            output = index - FIRST_OUTPUT
            raw_activity = bool(data[28] & (1 << output))
            if raw_activity:
                ratio = _read_field(MINI_RATIO_ADDRESSES[output], 1, blocks)
                activity = ratio[0] != 0 if ratio is not None else None
            else:
                activity = False
        meters.append(Meter(level, panel_limit=activity, output_dynamics_raw=raw_activity, editor_level_db=level))
    signal, clip = data[29:31]
    return tuple(meters), (bool(signal) if signal <= 1 else None, bool(clip) if clip <= 1 else None)


def fir_limiter_address(output: int) -> int:
    return 658 + 108 * (output - FIRST_OUTPUT)


def _fir_panel_limit(output: int, active: bool, blocks: dict[int, bytes]) -> bool | None:
    address = fir_limiter_address(output)
    ratio = read_word(address, blocks)
    threshold = read_word(address + 8, blocks)
    if ratio == 0 or threshold == CLASSIC_LIMITER_BYPASS_THRESHOLD:
        return False
    if ratio is None or threshold is None:
        return None
    return active


def decode_meters(
    firmware: str, data: bytes, blocks: dict[int, bytes] | None = None,
) -> tuple[Meter, ...]:
    classic = uses_classic_meters(firmware)
    meter_profile = CLASSIC_PROFILE if classic else PROFILES[firmware]
    if not is_reply(data, 0x40) or len(data) != meter_profile.meter_size:
        raise DspError("invalid_meter")
    meters = []
    configuration = blocks if blocks is not None else {}
    for index in meter_channel_indices(firmware):
        offset = 4 + index * 3
        low, high, fraction = data[offset:offset + 3]
        raw = low | (high << 8)
        # The editor restores 0xBBAACC00 from the three transmitted bytes.
        packed = bytes((high, low, fraction, 0))
        packed_word = int.from_bytes(packed, "big")
        level = editor_level = clip = None
        if not classic and high == 0xFF:
            editor_level, clip = -140.0, False
            level = -60.0 if firmware == FIR_FIRMWARE else editor_level
        elif packed_word < 0x7F800000 or (classic and packed_word == 0x80000000):
            amplitude, = unpack(">f", packed)
            editor_level = 20 * log10(amplitude or 1e-7)
            if firmware == FIR_FIRMWARE:
                level = max(-60.0, (raw + fraction / 256 - 15397.5257354183) / 21.1860578791)
                off, on = FIR_V0113P_CLIP_BOUNDS[index]
                if packed_word <= off or packed_word >= on:
                    clip = packed_word >= on
            else:
                level = editor_level
                clip_word = CLASSIC_INPUT_CLIP_WORD if index < FIRST_OUTPUT else CLASSIC_OUTPUT_CLIP_WORD
                if packed_word != clip_word:
                    clip = amplitude > 0 and packed_word > clip_word
        limiter = compressor = panel_limit = None
        if index >= FIRST_OUTPUT:
            mask = 1 << (index - FIRST_OUTPUT)
            limiter = bool(data[41] & mask)
            if firmware == FIR_FIRMWARE:
                panel_limit = _fir_panel_limit(index, limiter, configuration)
            elif classic:
                compressor = bool(data[40] & mask)
                panel_limit = _classic_panel_limit(firmware, index, compressor, limiter, configuration)
        meters.append(Meter(level, clip, limiter, compressor, panel_limit, editor_level_db=editor_level))
    return tuple(meters)
