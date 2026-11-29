"""Read-only USB configuration of the 4x4 Mini and Mini Pro V010."""

from dataclasses import dataclass
from math import floor
from struct import unpack_from

from .compressors import CompressorState
from .gates import GATE_RECORD, GateState
from .presets import PresetSlot
from .protocol import CROSSOVER_MODES, LinkGroup, Settings, decode_link_bank, gain_from_word
from .tone import TestToneState


def channel_name(raw: bytes) -> str:
    return "".join(chr(b) if 32 <= b <= 126 else "?" for b in raw.split(b"\0", 1)[0])


@dataclass(frozen=True)
class MiniPresetSlot(PresetSlot):
    @property
    def name(self) -> str:
        return channel_name(self.raw_name.replace(b"\0", b" ")).rstrip(" ")


def mini_frequency(raw: int) -> float | None:
    return 1000 * 2 ** ((raw - 170) / 30) if raw <= 300 else None


@dataclass(frozen=True)
class MiniFilter:
    frequency_raw: int
    mode_raw: int

    @property
    def frequency_hz(self) -> float | None:
        return mini_frequency(self.frequency_raw)

    @property
    def mode(self) -> str | None:
        return CROSSOVER_MODES[self.mode_raw] if self.mode_raw <= 10 else None


@dataclass(frozen=True)
class MiniPeqBand:
    gain_raw: int
    frequency_raw: int
    q_raw: int
    type_raw: int
    bypassed: bool
    global_bypassed: bool

    @property
    def gain_db(self) -> float | None:
        return (self.gain_raw - 120) / 10 if self.gain_raw <= 240 else None

    @property
    def frequency_hz(self) -> float | None:
        return mini_frequency(self.frequency_raw)

    @property
    def q(self) -> float | None:
        if self.q_raw > 100:
            return None
        scale = 100 if self.q_raw <= 20 else 10 if self.q_raw <= 61 else 1
        return floor(2 ** ((self.q_raw - 16) / 12) * scale + 0.5) / scale

    @property
    def filter_type(self) -> str | None:
        types = ("peak", "low-shelf", "high-shelf", "lp12", "hp12", "allpass1", "allpass2")
        return types[self.type_raw] if self.type_raw < len(types) else None


@dataclass(frozen=True)
class MiniSettings:
    names: tuple[str, ...]
    channels: tuple[Settings, ...]
    links: tuple[LinkGroup | None, ...]
    link_words: tuple[int, ...]
    routes: tuple[tuple[bool, ...], ...]
    crossovers: tuple[tuple[MiniFilter, MiniFilter], ...]
    peq: tuple[tuple[MiniPeqBand, ...], ...]
    gates: tuple[GateState, ...]
    compressors: tuple[CompressorState, ...]
    tone: TestToneState


def decode_mini_settings(config: bytes) -> MiniSettings:
    if len(config) != 480:
        raise ValueError("Expected 480 configuration bytes")

    def word(offset):
        return unpack_from("<H", config, offset)[0]

    names, channels, routes, crossovers, peq, gates, compressors = [], [], [], [], [], [], []
    for index in range(8):
        output = index >= 4
        local = index % 4
        base = 112 + 74 * local if output else 16 + 24 * local
        names.append(channel_name(config[base:base + 8]))
        gain_offset = base + (66 if output else 18)
        gain, phase = unpack_from("<HH", config, gain_offset)
        delay = word(gain_offset + 4) if output else None
        mask = word(410 if output else 408)
        channels.append(Settings(gain_from_word(gain) if gain <= 400 else None, bool(mask & (1 << local)),
                                 delay / 48 if delay is not None and delay <= 680 * 48 else None, bool(phase)))
        if not output:
            gates.append(GateState(*GATE_RECORD.unpack_from(config, base + 10)))
            continue
        route, high, low, high_mode, low_mode = unpack_from("<HHHBB", config, base + 8)
        routes.append(tuple(bool(route & (1 << i)) for i in range(4)))
        crossovers.append((MiniFilter(high, high_mode), MiniFilter(low, low_mode)))
        bypass = word(412 + 2 * local)
        global_bypassed = bool(word(428) & (1 << local))
        peq.append(tuple(
            MiniPeqBand(*unpack_from("<HHBB", config, base + 16 + 6 * band), bool(bypass & (1 << band)), global_bypassed)
            for band in range(7)
        ))
        ratio, knee, attack, release, threshold = unpack_from("<BBHHH", config, base + 58)
        compressors.append(CompressorState(ratio, attack, release, knee, threshold))
    inputs = tuple(word(38 + 24 * i) for i in range(4))
    outputs = tuple(word(184 + 74 * i) for i in range(4))
    links = (*(decode_link_bank(inputs, 0) or (None,) * 4), *(decode_link_bank(outputs, 4) or (None,) * 4))
    return MiniSettings(tuple(names), tuple(channels), links, inputs + outputs, tuple(routes), tuple(crossovers),
                        tuple(peq), tuple(gates), tuple(compressors), TestToneState(*unpack_from("<HH", config, 420)))
