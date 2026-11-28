"""Routing masks and crosspoint gains in the two DSP configuration layouts."""

from dataclasses import dataclass
from decimal import Decimal
from struct import unpack

from .protocol import (
    BLOCK_SIZE, CHANNELS, FIR_FIRMWARE, FIRST_OUTPUT, DspError, _read_field, gain_from_word, gain_word,
)

MAX_MASK = 0x0F
RECORD_SIZE = 10


@dataclass(frozen=True)
class MatrixRow:
    mask: int
    gains_raw: tuple[int, ...]

    @property
    def gains_db(self) -> tuple[float, ...]:
        return tuple(gain_from_word(raw) for raw in self.gains_raw)

    def routes_input(self, index: int) -> bool:
        return bool(self.mask & (1 << index))


def matrix_address(firmware: str, output: int) -> int:
    slot = output - FIRST_OUTPUT
    return 576 + 108 * slot if firmware == FIR_FIRMWARE else 584 + 104 * slot


def matrix_blocks(firmware: str, output: int | None = None) -> tuple[int, ...]:
    outputs = range(FIRST_OUTPUT, len(CHANNELS)) if output is None else (output,)
    blocks = set()
    for index in outputs:
        address = matrix_address(firmware, index)
        blocks.update((address // BLOCK_SIZE, (address + RECORD_SIZE - 1) // BLOCK_SIZE))
    return tuple(sorted(blocks))


def decode_matrix_row(firmware: str, output: int, blocks: dict[int, bytes]) -> MatrixRow | None:
    record = _read_field(matrix_address(firmware, output), RECORD_SIZE, blocks)
    if record is None:
        return None
    route, *gains = unpack("<5H", record)
    # FIR has one route byte and padding. V0104 assigns only the low four bits.
    if (firmware == FIR_FIRMWARE and (route & 0xFF) > MAX_MASK) or max(gains) > 280:
        return None
    return MatrixRow(route & MAX_MASK, tuple(gains))


def matrix_gain_word(firmware: str, db: float) -> int:
    if type(db) not in (int, float) or not -60 <= db <= 0:
        raise DspError("invalid_matrix_gain")
    if firmware == FIR_FIRMWARE:
        return gain_word(db)
    # The V0104 editor truncates tenths, including the coarse steps below -20 dB.
    tenths = int(Decimal(str(db)) * 10)
    position = int((tenths + 200) / 5) - 200 if tenths < -200 else tenths
    return position + 280
