"""Shared console representations of the native DSP records."""

from dataclasses import asdict

from .fir_generator import GENERATOR_OUTPUTS
from .protocol import (
    CHANNELS,
    CHANNEL_LINK_FIRMWARES,
    CLASSIC_READ_ONLY_FIRMWARE,
    CROSSOVER_MODES,
    FIR_FIRMWARE,
    FIRST_OUTPUT,
    MINI_FIRMWARE,
    crossover_location,
    meter_channel_indices,
)
from .tone import supports_test_tone_read, supports_test_tone_write
from .limiters import RATIO_LABELS


WINDOWS = (
    "rect",
    "0x01",
    "0x02",
    "hamming",
    "blackman",
    "sine",
    "sinc",
    "nuttall",
    "kaiser",
    "blackman-nuttall",
    "blackman-harris",
)
SOURCES = ("analog", "pink", "white", "sine")
SCALARS = {"gain": "gain_db", "mute": "muted", "phase": "phase", "delay": "delay_ms", "name": "name"}
PRESETS = ("presets-json", "active-preset-slot", "preset-name-json")


def features(firmware, session):
    indices = meter_channel_indices(firmware)
    channels = [CHANNELS[i] for i in indices]
    inputs = [CHANNELS[i] for i in indices if i < FIRST_OUTPUT]
    outputs = [CHANNELS[i] for i in indices if i >= FIRST_OUTPUT]
    reads = {op: channels for op in ("status", "channel-status", "meters", "capabilities")}
    writes = {}
    actions = []
    if session and session.presets_supported:
        reads.update({op: channels for op in PRESETS})
        actions += ["preset-recall", "preset-store"]
    if firmware in MINI_FIRMWARE:
        reads.update({op: channels for op in ("mini-links-json", "links-json", "test-tone")})
        reads.update(
            {op: outputs for op in ("crossovers-json", "peq-json", "matrix-json", "output-compressors-json")}
        )
        reads["gates-json"] = inputs
        if not session:
            reads.update({op: channels for op in PRESETS})
            actions += ["simulation-recall", "simulation-store"]
            writes["mute"] = ["Out1"]
    else:
        full = not session.meter_only
        compact = session.compact_scalars
        lan = not session.link.usb
        fir = firmware == FIR_FIRMWARE
        if firmware in CHANNEL_LINK_FIRMWARES:
            reads["links-json"] = channels
        filters = [CHANNELS[i] for i in indices if crossover_location(firmware, i)]
        if filters:
            reads["crossovers-json"] = filters
        if full or compact:
            reads.update({"peq-json": channels, "matrix-json": outputs})
            if lan or session.usb_processing_edits:
                writes["peq"] = channels
            if lan or session.fir_usb_channel_edits:
                writes.update({op: channels for op in ("gain", "mute", "delay")})
                writes["crossover"] = filters
                if full:
                    writes["phase"] = channels
            if lan:
                writes.update({"route": outputs, "matrix-gain": outputs})
        if full and lan:
            writes["name"] = channels
        if full or compact or firmware == CLASSIC_READ_ONLY_FIRMWARE:
            side = "input" if fir else "output"
            bank = inputs if fir else outputs
            reads.update({"gates-json": inputs, "limiters-json": outputs, side + "-compressors-json": bank})
            if (lan and (full or compact)) or session.usb_processing_edits:
                writes.update({"gate": inputs, "limiter": outputs, side + "-compressor": bank})
        if fir:
            reads.update({"fir-mode-json": outputs, "fir-json": outputs})
            if lan or session.fir_usb_channel_edits:
                writes["fir-mode"] = outputs
            if lan:
                reads["fir-backup"] = ["InA", "InB", "Out8"]
                writes["fir-generator"] = [CHANNELS[i] for i in GENERATOR_OUTPUTS]
        if supports_test_tone_read(firmware, usb=not lan):
            reads["test-tone"] = channels
        if supports_test_tone_write(firmware, usb=not lan):
            actions += ["test-tone-source", "test-tone-sine"]
    if session and session.link_edits_supported:
        reads["link-edit-capabilities"] = channels
        actions += ["link-edit-preview", "link-edit-apply", "link-edit-discard"]
    return inputs, outputs, reads, writes, actions


def write_targets(session, writes):
    guarded = {"crossover", "peq"}
    if session and session.compact_scalars:
        guarded.update(("gain", "mute", "delay", "gate", "output-compressor", "limiter"))
    elif session and session.usb_processing_edits:
        guarded.update(("gain", "mute", "delay", "phase", "gate", "input-compressor", "output-compressor",
                        "limiter", "fir-mode"))

    independent = set()
    unavailable = set()
    if guarded.intersection(writes):
        groups = session.read_link_groups()
        if session.fir_usb_channel_edits and None in groups:
            unavailable.update(("gain", "mute", "phase", "delay"))
        independent = {CHANNELS[i] for i, group in enumerate(groups) if group and group.members == (i,)}

    return {
        "--set-" + op: [c for c in channels if c in independent and op not in unavailable] if op in guarded else channels
        for op, channels in writes.items()
    }


def scalar(channel, value, name):
    polarity = value.polarity_inverted
    return {
        "id": channel,
        "gain_db": value.gain_db,
        "muted": value.muted,
        "delay_ms": value.delay_ms,
        "phase": None if polarity is None else "inverted" if polarity else "normal",
        "name": name,
    }


def link_row(channel, group):
    if group is None:
        return dict(channel=channel, state="unknown", owner=None, members=[])
    if len(group.members) == 1:
        return dict(channel=channel, state="independent", owner=None, members=[])
    return dict(
        channel=channel,
        state="linked",
        owner=CHANNELS[group.owner],
        members=[CHANNELS[i] for i in group.members],
    )


def peq_row(index, band):
    if band is None:
        return {"band": index}
    return dict(
        band=index,
        frequency_hz=band.frequency_hz,
        q=band.q,
        gain_db=band.gain_db,
        type=band.filter_type or "unknown",
        bypass=band.bypassed,
        gain_raw=band.gain_raw,
        frequency_raw=band.frequency_raw,
        q_raw=band.q_raw,
        type_raw=band.type_raw,
    )


def crossover_row(channel, pair):
    row = {"channel": channel}
    if pair:
        for kind, item in zip(("hp", "lp"), pair):
            mini = hasattr(item, "mode_raw")
            mode = item.mode_raw if mini else item.mode
            choices = CROSSOVER_MODES[:11] if mini else CROSSOVER_MODES
            row[kind] = {
                "frequency_hz": item.frequency_hz,
                "mode": choices[mode].lower() if mode < len(choices) else "unknown",
                "frequency_raw": item.frequency_raw,
                "mode_raw": mode,
            }
            if not mini and not item.writable:
                row[kind]["writable"] = False
    return row


def dynamics_row(channel, state, mini=False):
    if state is None:
        return {"channel": channel}
    row = dict(channel=channel, **asdict(state.values))
    if "type_index" in row:
        row["type"] = row.pop("type_index")
    if mini:
        gate = "hold_ms" in row
        for key, maximum in (("attack_ms", 999), ("release_ms", 3000), ("hold_ms", 999), ("knee_db", 12)):
            if row.get(key, 0) > maximum:
                row[key] = None
        if state.threshold_raw > (180 if gate else 220):
            row["threshold_db"] = None
        if gate:
            row["bypass"] = state.threshold_raw == 0 if row["threshold_db"] is not None else None
        else:
            ratio = state.ratio
            row["ratio_label"] = RATIO_LABELS[ratio] if ratio < len(RATIO_LABELS) else "unknown"
            row["bypass"] = ratio == 0 if ratio < len(RATIO_LABELS) else None
    return row


def tone_row(firmware, tone):
    return dict(
        firmware=firmware,
        source=SOURCES[tone.source_raw] if tone.source_raw < len(SOURCES) else None,
        source_raw=tone.source_raw,
        sine_selector_raw=tone.sine_selector,
        sine_frequency_hz=tone.frequency_hz,
    )
