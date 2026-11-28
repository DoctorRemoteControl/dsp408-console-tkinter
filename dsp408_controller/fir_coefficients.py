"""Read the verified FIR408 coefficient spans and export their Float32 values."""

import os
from collections.abc import Iterator, Sequence
from math import isfinite
from pathlib import Path
from struct import unpack
from tempfile import NamedTemporaryFile

from .protocol import DspError

FIRST_TAP = {0: 0, 1: 2048, 11: 15360}
COEFFICIENT_COUNT = 512
TAPS_PER_WINDOW = 13
WINDOW_DATA_SIZE = TAPS_PER_WINDOW * 4


def coefficient_windows(channel: int) -> Iterator[tuple[int, int, int]]:
    position = FIRST_TAP[channel]
    remaining = COEFFICIENT_COUNT
    while remaining:
        window, slot = divmod(position, TAPS_PER_WINDOW)
        count = min(remaining, TAPS_PER_WINDOW - slot)
        yield window, slot, count
        position += count
        remaining -= count


def decode_coefficient_window(data: bytes, slot: int, count: int, *, first: bool, padded: bool) -> tuple[float, ...]:
    if len(data) != WINDOW_DATA_SIZE:
        raise DspError("fir_coefficients_incomplete")
    selected = data[4 * slot:4 * (slot + count)]
    if first and selected == b"\xff" * len(selected):
        raise DspError("fir_coefficients_unavailable")
    values = unpack(f"<{count}f", selected)
    if not all(map(isfinite, values)) or (padded and data[4 * count:] != b"\xff" * (WINDOW_DATA_SIZE - 4 * count)):
        raise DspError("fir_coefficients_incomplete")
    return values


def save_coefficients(path: Path, values: Sequence[float]) -> None:
    if len(values) != COEFFICIENT_COUNT or not all(map(isfinite, values)):
        raise DspError("fir_coefficients_incomplete")
    # Nine significant digits preserve every finite Float32 when parsed again.
    lines = (format(value, ".9g") for value in values)
    content = "\n".join("-0.0" if line == "-0" else line for line in lines) + "\n"
    temporary = None
    try:
        with NamedTemporaryFile(mode="w", encoding="utf-8", newline="\n", dir=path.parent,
                                prefix=".fir-coefficients-", delete=False) as handle:
            temporary = Path(handle.name)
            handle.write(content)
        os.replace(temporary, path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
