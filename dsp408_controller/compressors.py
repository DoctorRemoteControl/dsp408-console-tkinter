"""Classic output and FIR input compressor records."""

from dataclasses import dataclass, replace
from decimal import Decimal
from struct import Struct

from .limiters import RATIO_LABELS, limiter_indices
from .protocol import (
    BLOCK_SIZE, CLASSIC_OUTPUT_COMPRESSOR_ADDRESS, CLASSIC_OUTPUT_RECORD_STRIDE,
    COMPACT_METER_LAYOUTS, COMPACT_OUTPUT_DYNAMICS_SIZE, FIR_FIRMWARE, FIRST_OUTPUT, DspError,
    _read_field, compact_output_dynamics_address, crossover_frequency_word, frequency_hz,
)

CLASSIC_RECORD = Struct("<5H")
FIR_RECORD = Struct("<6HBB")
COMPRESSOR_TYPES = ("Bypass", "LC6", "LC12", "HC6", "HC12", "1.0", "2.0", "3.0", "5.0", "10.0")


@dataclass(frozen=True)
class CompressorValues:
    threshold_db: float
    ratio: int
    attack_ms: int
    release_ms: int
    knee_db: int
    frequency_hz: float | None
    type_index: int | None


@dataclass(frozen=True)
class CompressorState:
    ratio: int
    attack_raw: int
    release_raw: int
    knee_raw: int
    threshold_raw: int
    frequency_raw: int | None = None
    context: int | None = None
    type_index: int | None = None
    revision: bytes | None = None

    @property
    def values(self) -> CompressorValues:
        hz = None if self.frequency_raw is None else frequency_hz(self.frequency_raw)
        return CompressorValues(self.threshold_raw / 2 - 90, self.ratio, self.attack_raw + 1,
                                self.release_raw + 1, self.knee_raw, hz, self.type_index)

    @property
    def writable(self) -> bool:
        return self.ratio < len(RATIO_LABELS) and self.knee_raw <= 12 and (
            self.type_index is None or self.type_index < len(COMPRESSOR_TYPES)
        )

    def write_args(self) -> tuple[int, ...]:
        words = (self.ratio, self.attack_raw, self.release_raw, self.knee_raw, self.threshold_raw)
        if self.frequency_raw is None:
            return tuple(CLASSIC_RECORD.pack(*words))
        return tuple(FIR_RECORD.pack(*words, self.frequency_raw, self.context, self.type_index))


def compressor_indices(firmware: str) -> range:
    return range(FIRST_OUTPUT) if firmware == FIR_FIRMWARE else limiter_indices(firmware)


def compressor_location(firmware: str, index: int) -> tuple[int, Struct]:
    if firmware == FIR_FIRMWARE:
        return 128 + 138 * index, FIR_RECORD
    if firmware in COMPACT_METER_LAYOUTS:
        return compact_output_dynamics_address(index), CLASSIC_RECORD
    return CLASSIC_OUTPUT_COMPRESSOR_ADDRESS + CLASSIC_OUTPUT_RECORD_STRIDE * (index - FIRST_OUTPUT), CLASSIC_RECORD


def compressor_blocks(firmware: str, index: int | None = None) -> tuple[int, ...]:
    indices = compressor_indices(firmware) if index is None else (index,)
    blocks = set()
    for channel in indices:
        start, record = compressor_location(firmware, channel)
        blocks.update((start // BLOCK_SIZE, (start + record.size - 1) // BLOCK_SIZE))
    return tuple(sorted(blocks))


def decode_compressor(firmware: str, index: int, blocks: dict[int, bytes]) -> CompressorState | None:
    address, shape = compressor_location(firmware, index)
    compact = firmware in COMPACT_METER_LAYOUTS
    record = _read_field(address, COMPACT_OUTPUT_DYNAMICS_SIZE if compact else shape.size, blocks)
    if record is None:
        return None
    state = CompressorState(*shape.unpack_from(record))
    if (state.attack_raw >= 999 or not 9 <= state.release_raw < 3000 or state.threshold_raw > 220
            or (state.frequency_raw is not None and state.frequency_raw > 300)):
        return None
    return replace(state, revision=record) if compact else state


def encode_compressor(firmware: str, values: CompressorValues, baseline: CompressorState) -> CompressorState:
    if not isinstance(values, CompressorValues):
        raise DspError("invalid_compressor")
    if (type(values.threshold_db) not in (int, float) or not -90 <= values.threshold_db <= 20
            or type(values.ratio) is not int or not 0 <= values.ratio < len(RATIO_LABELS)
            or type(values.attack_ms) is not int or not 1 <= values.attack_ms <= 999
            or type(values.release_ms) is not int or not 10 <= values.release_ms <= 3000
            or type(values.knee_db) is not int or not 0 <= values.knee_db <= 12):
        raise DspError("invalid_compressor")
    threshold = int((Decimal(str(values.threshold_db)) + 90) * 2 + Decimal("0.5"))
    words = (values.ratio, values.attack_ms - 1, values.release_ms - 1, values.knee_db, threshold)
    if firmware != FIR_FIRMWARE:
        if values.frequency_hz is not None or values.type_index is not None:
            raise DspError("invalid_compressor")
        return CompressorState(*words)
    if type(values.type_index) is not int or not 0 <= values.type_index < len(COMPRESSOR_TYPES):
        raise DspError("invalid_compressor")
    try:
        frequency = crossover_frequency_word(values.frequency_hz)
    except DspError as exc:
        raise DspError("invalid_compressor") from exc
    if values.frequency_hz == baseline.values.frequency_hz:
        frequency = baseline.frequency_raw
    return CompressorState(*words, frequency, baseline.context, values.type_index)
