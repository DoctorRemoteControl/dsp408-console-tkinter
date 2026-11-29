"""Output limiter records for classic DSP408 and FIR408."""

from dataclasses import dataclass
from decimal import Decimal
from struct import pack, unpack

from .protocol import (
    BLOCK_SIZE, CHANNELS, CLASSIC_OUTPUT_LIMITER_ADDRESS, CLASSIC_OUTPUT_RECORD_STRIDE,
    COMPACT_METER_LAYOUTS, COMPACT_OUTPUT_DYNAMICS_SIZE, FIR_FIRMWARE, FIRST_OUTPUT,
    DspError, _read_field, compact_output_dynamics_address,
)

RATIO_LABELS = ("1:1.0", "1:1.1", "1:1.3", "1:1.5", "1:1.7", "1:2.0", "1:2.5", "1:3.0",
                "1:3.5", "1:4.0", "1:5.0", "1:6.0", "1:8.0", "1:10", "1:20", "Limit")


@dataclass(frozen=True)
class LimiterValues:
    threshold_db: float
    ratio: int | None
    attack_ms: int
    release_ms: int
    knee_db: float


@dataclass(frozen=True)
class LimiterState:
    ratio: int | None
    attack_raw: int
    release_raw: int
    knee_raw: int
    threshold_raw: int
    revision: bytes | None = None

    @property
    def values(self) -> LimiterValues:
        return LimiterValues(self.threshold_raw / 2 - 90, self.ratio, self.attack_raw + 1,
                             self.release_raw + 1, self.knee_raw)

    @property
    def writable(self) -> bool:
        return self.knee_raw <= 12 and (self.ratio is None or self.ratio < len(RATIO_LABELS))

    def write_args(self) -> tuple[int, ...]:
        words = (self.attack_raw, self.release_raw, self.knee_raw, self.threshold_raw)
        if self.ratio is not None:
            words = (self.ratio, *words)
        return tuple(pack(f"<{len(words)}H", *words))


def limiter_location(firmware: str, output: int) -> tuple[int, int]:
    slot = output - FIRST_OUTPUT
    if firmware == FIR_FIRMWARE:
        return 658 + 108 * slot, 10
    if firmware in COMPACT_METER_LAYOUTS:
        return compact_output_dynamics_address(output) + 10, 8
    return CLASSIC_OUTPUT_LIMITER_ADDRESS + CLASSIC_OUTPUT_RECORD_STRIDE * slot, 8


def limiter_indices(firmware: str) -> range:
    compact = COMPACT_METER_LAYOUTS.get(firmware)
    return range(FIRST_OUTPUT, FIRST_OUTPUT + compact.output_count if compact else len(CHANNELS))


def limiter_blocks(firmware: str, output: int | None = None) -> tuple[int, ...]:
    outputs = limiter_indices(firmware) if output is None else (output,)
    blocks = set()
    for index in outputs:
        address, size = limiter_location(firmware, index)
        blocks.update((address // BLOCK_SIZE, (address + size - 1) // BLOCK_SIZE))
    return tuple(sorted(blocks))


def decode_limiter(firmware: str, output: int, blocks: dict[int, bytes]) -> LimiterState | None:
    address, size = limiter_location(firmware, output)
    revision = None
    if firmware in COMPACT_METER_LAYOUTS:
        revision = _read_field(compact_output_dynamics_address(output), COMPACT_OUTPUT_DYNAMICS_SIZE, blocks)
        if revision is None:
            return None
        record = revision[-size:]
    else:
        record = _read_field(address, size, blocks)
    if record is None:
        return None
    words = unpack(f"<{size // 2}H", record)
    attack, release, knee, threshold = words[-4:]
    if attack >= 999 or not 9 <= release < 3000 or threshold > 220:
        return None
    return LimiterState(words[0] if size == 10 else None, attack, release, knee, threshold, revision)


def encode_limiter(firmware: str, values: LimiterValues) -> LimiterState:
    if not isinstance(values, LimiterValues):
        raise DspError("invalid_limiter")
    fir = firmware == FIR_FIRMWARE
    ratio = values.ratio
    if (fir and (type(ratio) is not int or not 0 <= ratio < len(RATIO_LABELS))) or (not fir and ratio is not None):
        raise DspError("invalid_limiter")
    if (type(values.threshold_db) not in (float, int) or not -90 <= values.threshold_db <= 20
            or type(values.attack_ms) is not int or not 1 <= values.attack_ms <= 999
            or type(values.release_ms) is not int or not 10 <= values.release_ms <= 3000
            or type(values.knee_db) not in (float, int) or not 0 <= values.knee_db <= 12
            or (fir and int(values.knee_db) != values.knee_db)):
        raise DspError("invalid_limiter")
    threshold = int((Decimal(str(values.threshold_db)) + 90) * 2 + Decimal("0.5"))
    return LimiterState(ratio, values.attack_ms - 1, values.release_ms - 1, int(values.knee_db), threshold)
