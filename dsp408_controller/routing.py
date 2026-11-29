"""Routing masks and crosspoint gains for the supported DSP configurations."""

from dataclasses import dataclass
from decimal import Decimal
from struct import unpack

from .protocol import (
    BLOCK_SIZE, COMPACT_METER_LAYOUTS, FIR_FIRMWARE, FIRST_OUTPUT, DspError, _read_field, gain_from_word,
    gain_word, meter_channel_indices,
)

MAX_MASK = 0x0F
RECORD_SIZE = 10


@dataclass(frozen=True)
class MatrixRow:
    mask: int
    gains_raw: tuple[int, ...]
    revision: bytes | None = None

    @property
    def gains_db(self) -> tuple[float, ...]:
        return tuple(gain_from_word(raw) for raw in self.gains_raw)

    def routes_input(self, index: int) -> bool:
        return bool(self.mask & (1 << index))


def supports_compact_matrix(firmware: str) -> bool:
    return firmware in COMPACT_METER_LAYOUTS


def matrix_input_count(firmware: str) -> int:
    return 2 if supports_compact_matrix(firmware) else FIRST_OUTPUT


def matrix_output_indices(firmware: str) -> tuple[int, ...]:
    return tuple(index for index in meter_channel_indices(firmware) if index >= FIRST_OUTPUT)


def matrix_record_size(firmware: str) -> int:
    return 6 if supports_compact_matrix(firmware) else RECORD_SIZE


def matrix_address(firmware: str, output: int) -> int:
    slot = output - FIRST_OUTPUT
    if supports_compact_matrix(firmware):
        return 304 + 100 * slot
    return 576 + 108 * slot if firmware == FIR_FIRMWARE else 584 + 104 * slot


def matrix_blocks(firmware: str, output: int | None = None) -> tuple[int, ...]:
    outputs = matrix_output_indices(firmware) if output is None else (output,)
    size = matrix_record_size(firmware)
    blocks = set()
    for index in outputs:
        address = matrix_address(firmware, index)
        blocks.update((address // BLOCK_SIZE, (address + size - 1) // BLOCK_SIZE))
    return tuple(sorted(blocks))


def decode_matrix_row(firmware: str, output: int, blocks: dict[int, bytes]) -> MatrixRow | None:
    record = _read_field(matrix_address(firmware, output), matrix_record_size(firmware), blocks)
    if record is None:
        return None
    if supports_compact_matrix(firmware):
        route, gain_a, gain_b = unpack("<3H", record)
        if route > 3 or max(gain_a, gain_b) > 280:
            return None
        return MatrixRow(route, (gain_a, gain_b), record)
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
