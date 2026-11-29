"""Input gate records for DSP408 and FIR408."""

from dataclasses import dataclass
from decimal import Decimal
from struct import Struct

from .protocol import BLOCK_SIZE, COMPACT_METER_LAYOUTS, FIR_FIRMWARE, FIRST_OUTPUT, DspError, _read_field

GATE_RECORD = Struct("<4H")


@dataclass(frozen=True)
class GateValues:
    threshold_db: float
    attack_ms: int
    release_ms: int
    hold_ms: int


@dataclass(frozen=True)
class GateState:
    attack_raw: int
    release_raw: int
    hold_raw: int
    threshold_raw: int

    @property
    def values(self) -> GateValues:
        return GateValues(self.threshold_raw / 2 - 90, self.attack_raw + 1,
                          self.release_raw + 1, self.hold_raw + 1)

    def write_args(self) -> tuple[int, ...]:
        return tuple(GATE_RECORD.pack(self.attack_raw, self.release_raw, self.hold_raw, self.threshold_raw))


def gate_address(firmware: str, index: int) -> int:
    return 24 + (138 if firmware == FIR_FIRMWARE else 140) * index


def gate_indices(firmware: str) -> range:
    return range(2 if firmware in COMPACT_METER_LAYOUTS else FIRST_OUTPUT)


def gate_blocks(firmware: str, index: int | None = None) -> tuple[int, ...]:
    inputs = gate_indices(firmware) if index is None else (index,)
    blocks = set()
    for channel in inputs:
        start = gate_address(firmware, channel)
        blocks.update((start // BLOCK_SIZE, (start + GATE_RECORD.size - 1) // BLOCK_SIZE))
    return tuple(sorted(blocks))


def decode_gate(firmware: str, index: int, blocks: dict[int, bytes]) -> GateState | None:
    record = _read_field(gate_address(firmware, index), GATE_RECORD.size, blocks)
    if record is None:
        return None
    attack, release, hold, threshold = GATE_RECORD.unpack(record)
    # Earlier settings may contain release and hold values below the editor minimum.
    if attack >= 999 or release >= 3000 or hold >= 999 or threshold > 180:
        return None
    return GateState(attack, release, hold, threshold)


def encode_gate(values: GateValues) -> GateState:
    if not isinstance(values, GateValues):
        raise DspError("invalid_gate")
    if (type(values.threshold_db) not in (float, int) or not -90 <= values.threshold_db <= 0
            or type(values.attack_ms) is not int or not 1 <= values.attack_ms <= 999
            or type(values.release_ms) is not int or not 10 <= values.release_ms <= 3000
            or type(values.hold_ms) is not int or not 10 <= values.hold_ms <= 999):
        raise DspError("invalid_gate")
    threshold = int((Decimal(str(values.threshold_db)) + 90) * 2 + Decimal("0.5"))
    return GateState(values.attack_ms - 1, values.release_ms - 1, values.hold_ms - 1, threshold)
