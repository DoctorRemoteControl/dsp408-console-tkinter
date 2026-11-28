"""FIR408 output generator records and editor selectors."""

from dataclasses import dataclass
from struct import Struct

from .protocol import BLOCK_SIZE, CHANNELS, FIRST_OUTPUT, DspError, _read_field, crossover_frequency_word, frequency_hz

FILTER_TYPES = ("bypass", "lowpass", "highpass", "bandpass", "external")
WINDOWS = (
    "Rectangular", "Bartlett", "Hanning", "Hamming", "Blackman", "Sine", "Sinc", "Nuttall", "Kaiser",
    "Blackman–Nuttall", "Blackman–Harris",
)
GENERATOR_OUTPUTS = (4, 5, 11)
RECORD = Struct("<BBHHH")
MIN_TAPS, MAX_TAPS, TAP_STEP = 256, 1024, 32
MAX_TAP_INDEX = (MAX_TAPS - MIN_TAPS) // TAP_STEP
MAX_FREQUENCY_WORD = 300


@dataclass(frozen=True)
class FirGeneratorValues:
    kind: str
    window: int | None
    high_pass_hz: float | None
    low_pass_hz: float | None
    taps: int | None


@dataclass(frozen=True)
class FirGeneratorState:
    kind_raw: int
    window_raw: int
    hp_raw: int
    lp_raw: int
    taps_raw: int

    @property
    def record(self) -> bytes:
        return RECORD.pack(self.kind_raw, self.window_raw, self.hp_raw, self.lp_raw, self.taps_raw)

    @property
    def values(self) -> FirGeneratorValues:
        kind = FILTER_TYPES[self.kind_raw]
        if kind == "external":
            return FirGeneratorValues(kind, None, None, None, self.taps_raw if self.taps_raw <= MAX_TAPS else None)
        return FirGeneratorValues(
            kind,
            self.window_raw if self.window_raw < len(WINDOWS) else None,
            frequency_hz(self.hp_raw) if self.hp_raw <= MAX_FREQUENCY_WORD else None,
            frequency_hz(self.lp_raw) if self.lp_raw <= MAX_FREQUENCY_WORD else None,
            MIN_TAPS + TAP_STEP * self.taps_raw if self.taps_raw <= MAX_TAP_INDEX else None,
        )

    @property
    def editable(self) -> bool:
        return (self.kind_raw < len(FILTER_TYPES) - 1 and self.window_raw < len(WINDOWS)
                and max(self.hp_raw, self.lp_raw) <= MAX_FREQUENCY_WORD and self.taps_raw <= MAX_TAP_INDEX)


def generator_address(channel: int) -> int:
    return 596 + 108 * (channel - FIRST_OUTPUT)


def generator_blocks(index: int | None = None) -> tuple[int, ...]:
    outputs = range(FIRST_OUTPUT, len(CHANNELS)) if index is None else (index,)
    blocks = set()
    for channel in outputs:
        start = generator_address(channel)
        blocks.update((start // BLOCK_SIZE, (start + RECORD.size - 1) // BLOCK_SIZE))
    return tuple(sorted(blocks))


def decode_generator(index: int, blocks: dict[int, bytes]) -> FirGeneratorState | None:
    data = _read_field(generator_address(index), RECORD.size, blocks)
    return FirGeneratorState(*RECORD.unpack(data)) if data is not None and data[0] < len(FILTER_TYPES) else None


def encode_generator(values: FirGeneratorValues, baseline: FirGeneratorState) -> FirGeneratorState:
    if not isinstance(values, FirGeneratorValues):
        raise DspError("invalid_fir_generator")
    if (values.kind not in FILTER_TYPES[:-1] or type(values.window) is not int or not 0 <= values.window < len(WINDOWS)
            or type(values.taps) is not int or not MIN_TAPS <= values.taps <= MAX_TAPS or (values.taps - MIN_TAPS) % TAP_STEP):
        raise DspError("invalid_fir_generator")
    try:
        hp = crossover_frequency_word(values.high_pass_hz)
        lp = crossover_frequency_word(values.low_pass_hz)
    except DspError as exc:
        raise DspError("invalid_fir_generator") from exc
    previous = baseline.values
    if values.high_pass_hz == previous.high_pass_hz:
        hp = baseline.hp_raw
    if values.low_pass_hz == previous.low_pass_hz:
        lp = baseline.lp_raw
    return FirGeneratorState(FILTER_TYPES.index(values.kind), values.window, hp, lp, (values.taps - MIN_TAPS) // TAP_STEP)
