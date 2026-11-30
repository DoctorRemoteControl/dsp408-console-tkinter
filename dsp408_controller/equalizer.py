"""Parametric EQ records and selectors shared by the supported DSP profiles."""

from dataclasses import dataclass
from math import floor, log
from struct import pack, unpack

from .protocol import (
    BLOCK_SIZE, COMPACT_METER_LAYOUTS, FIR_FIRMWARE, FIRST_OUTPUT, DspError, _read_field,
    crossover_frequency_word, frequency_hz,
)

FILTER_TYPES = ("peak", "low-shelf", "high-shelf", "lp6", "lp12", "hp6", "hp12", "allpass1", "allpass2")
RECORD_SIZE = 6
MIN_Q = 0.4
MAX_Q = 128
Q_STEP = 1.0596
MAX_Q_SELECTOR = 100


def nominal_peq_q(raw: int) -> float:
    scale = 100 if raw <= 20 else 10 if raw <= 61 else 1
    return floor(2 ** ((raw - 16) / 12) * scale + 0.5) / scale


@dataclass(frozen=True)
class PeqValues:
    frequency_hz: float
    gain_db: float
    q: float
    filter_type: str
    bypassed: bool


@dataclass(frozen=True)
class PeqBand:
    gain_raw: int
    frequency_raw: int
    q_raw: int
    type_raw: int
    bypassed: bool
    global_bypassed: bool | None = None

    @property
    def gain_db(self) -> float:
        return (self.gain_raw - 120) / 10

    @property
    def frequency_hz(self) -> float:
        return frequency_hz(self.frequency_raw)

    @property
    def q(self) -> float:
        return nominal_peq_q(self.q_raw)

    @property
    def filter_type(self) -> str:
        return FILTER_TYPES[self.type_raw]

    def write_args(self, band: int) -> tuple[int, ...]:
        return tuple(pack("<BHHBBB", band, self.gain_raw, self.frequency_raw,
                          self.q_raw, self.type_raw, self.bypassed))


def peq_band_count(channel: int) -> int:
    return 8 if channel < FIRST_OUTPUT else 9


def supports_compact_peq(firmware: str) -> bool:
    return firmware in COMPACT_METER_LAYOUTS


def compact_peq_global_address(firmware: str) -> int:
    return 718 if COMPACT_METER_LAYOUTS[firmware].output_count == 4 else 922


def peq_locations(firmware: str, channel: int) -> tuple[int, int]:
    if supports_compact_peq(firmware):
        input_channel = channel < FIRST_OUTPUT
        base = 94 + 140 * channel if input_channel else 316 + 100 * (channel - FIRST_OUTPUT)
        selector = channel if input_channel else channel - 2
        mask_base = 700 if COMPACT_METER_LAYOUTS[firmware].output_count == 4 else 900
        return base, mask_base + 2 * selector
    if firmware == FIR_FIRMWARE:
        base = 80 + 138 * channel if channel < FIRST_OUTPUT else 604 + 108 * (channel - FIRST_OUTPUT)
        return base, 1436 + 2 * channel
    base = 94 + 140 * channel if channel < FIRST_OUTPUT else 600 + 104 * (channel - FIRST_OUTPUT)
    return base, 1412 + 2 * channel


def peq_blocks(firmware: str, channel: int, band: int | None = None) -> tuple[int, ...]:
    base, mask = peq_locations(firmware, channel)
    first = base + (band if band is not None else 0) * RECORD_SIZE
    last = first + (1 if band is not None else peq_band_count(channel)) * RECORD_SIZE - 1
    blocks = set(range(first // BLOCK_SIZE, last // BLOCK_SIZE + 1))
    blocks.update((mask // BLOCK_SIZE, (mask + 1) // BLOCK_SIZE))
    if supports_compact_peq(firmware):
        global_address = compact_peq_global_address(firmware)
        blocks.update((global_address // BLOCK_SIZE, (global_address + 3) // BLOCK_SIZE))
    return tuple(sorted(blocks))


def decode_peq_band(firmware: str, channel: int, band: int, blocks: dict[int, bytes]) -> PeqBand | None:
    base, mask_address = peq_locations(firmware, channel)
    record = _read_field(base + band * RECORD_SIZE, RECORD_SIZE, blocks)
    mask = _read_field(mask_address, 2, blocks)
    if record is None or mask is None:
        return None
    gain, frequency, q, filter_type = unpack("<HHBB", record)
    if gain > 240 or frequency > 300 or q > MAX_Q_SELECTOR or filter_type >= len(FILTER_TYPES):
        return None
    global_bypassed = None
    if supports_compact_peq(firmware):
        output = channel >= FIRST_OUTPUT
        global_address = compact_peq_global_address(firmware) + 2 * output
        global_mask = _read_field(global_address, 2, blocks)
        if global_mask is None:
            return None
        bit = 1 << (channel - FIRST_OUTPUT if output else channel)
        global_bypassed = bool(int.from_bytes(global_mask, "little") & bit)
    return PeqBand(gain, frequency, q, filter_type, bool(int.from_bytes(mask, "little") & (1 << band)), global_bypassed)


def compact_peq_state(firmware: str, channel: int, blocks: dict[int, bytes]) -> bytes | None:
    base, mask_address = peq_locations(firmware, channel)
    records = _read_field(base, peq_band_count(channel) * RECORD_SIZE, blocks)
    mask = _read_field(mask_address, 2, blocks)
    global_masks = _read_field(compact_peq_global_address(firmware), 4, blocks)
    if records is None or mask is None or global_masks is None:
        return None
    return records + mask + global_masks


def compact_peq_expected(before: bytes, band: int, target: PeqBand) -> bytes:
    expected = bytearray(before)
    address = band * RECORD_SIZE
    expected[address:address + RECORD_SIZE] = bytes(target.write_args(band)[1:-1])
    mask_offset = len(before) - 6
    mask = int.from_bytes(before[mask_offset:mask_offset + 2], "little")
    bit = 1 << band
    mask = mask | bit if target.bypassed else mask & ~bit
    expected[mask_offset:mask_offset + 2] = mask.to_bytes(2, "little")
    return bytes(expected)


def expected_peq_blocks(
    firmware: str, channel: int, band: int, target: PeqBand, before: dict[int, bytes],
) -> dict[int, bytearray]:
    expected = {key: bytearray(before[key]) for key in peq_blocks(firmware, channel, band)}
    base, mask = peq_locations(firmware, channel)
    for offset, value in enumerate(target.write_args(band)[1:-1]):
        block, pos = divmod(base + band * RECORD_SIZE + offset, BLOCK_SIZE)
        expected[block][pos] = value
    block, pos = divmod(mask + band // 8, BLOCK_SIZE)
    bit = 1 << (band % 8)
    if target.bypassed:
        expected[block][pos] |= bit
    else:
        expected[block][pos] &= ~bit
    return expected


def encode_peq_band(values: PeqValues, baseline: PeqBand, *, compact: bool = False) -> PeqBand:
    """Encode one band. The compact keyword is accepted for compatibility with older clients."""
    if (type(values.gain_db) not in (int, float) or not -12 <= values.gain_db <= 12
            or type(values.q) not in (int, float) or not MIN_Q <= values.q <= MAX_Q
            or values.filter_type not in FILTER_TYPES or type(values.bypassed) is not bool):
        raise DspError("invalid_peq")
    if values.frequency_hz == baseline.frequency_hz:
        frequency = baseline.frequency_raw
    else:
        frequency = crossover_frequency_word(values.frequency_hz)
    # Both full-size editors and the compact editors truncate signed tenths before applying the bias.
    gain = int(values.gain_db * 10) + 120
    q = baseline.q_raw
    if values.q != baseline.q:
        position = log(MAX_Q / values.q) / log(Q_STEP)
        # The editor checks the first digit after rounding the position to ten decimal places.
        fraction = f"{position:.10f}".partition(".")[2]
        q = MAX_Q_SELECTOR - int(position + (fraction[0] >= "5"))
    return PeqBand(gain, frequency, q, FILTER_TYPES.index(values.filter_type), values.bypassed)
