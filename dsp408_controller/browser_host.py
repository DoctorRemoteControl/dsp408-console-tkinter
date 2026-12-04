"""Independent DSP sessions shared by the desktop browser tabs.

The HTTP server serializes calls per device. Each read stores its native records with a
revision. Edits use those records as the baseline for DspSession's device checks.
"""

from contextlib import ExitStack
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation, ROUND_DOWN, ROUND_FLOOR
from hashlib import sha256
from ipaddress import ip_address
from math import isfinite
import secrets
import sys
from threading import Lock, RLock

from . import browser_data as data
from .compressors import CompressorValues
from .equalizer import PeqValues
from .fir_generator import FirGeneratorValues
from .gates import GateValues
from .limiters import LimiterValues
from .link_groups import LinkEditStore
from .links import HidLink, TcpLink, list_usb_devices, usb_endpoint
from .mini_simulation import MiniPresetSimulation
from .protocol import CHANNELS, CROSSOVER_MODES, FIR_FIRMWARE, MINI_FIRMWARE, DspError, uses_classic_meters
from .session import DspSession


class HostError(ValueError):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


def toggle(value, off="off", on="on"):
    if value not in (off, on):
        raise HostError("Invalid switch value")
    return value == on


def decimal_parameter(value):
    if type(value) not in (str, int, float):
        raise HostError("Expected a number")
    try:
        number = Decimal(str(value))
    except InvalidOperation:
        raise HostError("Expected a number") from None
    if not number.is_finite():
        raise HostError("Expected a finite number")
    return number


def db_value(value, minimum, maximum, *, channel_gain=False):
    db = decimal_parameter(value)
    if not minimum <= db <= maximum:
        raise HostError(f"Expected a dB value between {minimum} and {maximum}")
    if isinstance(value, str):
        if channel_gain:
            # All channel fader midpoints fall on exact hundredths. Preserve their lower side.
            db = db.quantize(Decimal("0.01"), rounding=ROUND_FLOOR)
        else:
            # Text controls use the first decimal before selecting a tenth or half-dB position.
            db = db.quantize(Decimal("0.1"), rounding=ROUND_DOWN)
    return float(db)


def number_parameter(value):
    number = float(decimal_parameter(value))
    if not isfinite(number):
        raise HostError("Expected a finite number")
    return number


def whole_number(value):
    number = decimal_parameter(value)
    if not 0 <= number <= 65535 or number != number.to_integral_value():
        raise HostError("Expected an unsigned whole number")
    return int(number)


def checked(result):
    status = result[0] if isinstance(result, tuple) else result
    if status == "stale":
        raise HostError("The device settings changed. Read the settings again.", 409)
    if status not in ("verified", True):
        raise HostError("The DSP acknowledged the change, but reported a different value.", 502)


@dataclass
class SimulationState:
    model: MiniPresetSimulation
    revision: int = 0


class BrowserDevice:
    def __init__(self, plans, device_id=None, label="", simulation=None):
        self.plans = plans
        self.device_id = device_id
        self.label = label
        self.simulation = simulation
        self.lock = Lock()
        self.native = ExitStack()
        self.session = self.preview = None
        self.transport = self.target = self.firmware = None
        self.snapshots = {}
        self.sequence = 0

    @property
    def simulator(self):
        return self.simulation.model if self.simulation else None

    def open(self, target):
        transport = target["transport"]
        if self.simulation:
            self.firmware = target["id"]
        else:
            with ExitStack() as stack:
                if transport == "tcp":
                    link = stack.enter_context(TcpLink.open(target["address"], target["port"]))
                else:
                    link = stack.enter_context(HidLink.open(target["id"]))
                pending = link.endpoint and self.plans.load(link.endpoint)
                self.session = DspSession(link, pending_link_edit=bool(pending))
                self.native = stack.pop_all()
                self.firmware = self.session.firmware
        self.transport, self.target = transport, target
        if not self.label:
            if self.simulator:
                suffix = "Simulation"
            else:
                suffix = target.get("id") or f"{target['address']}:{target['port']}"
            self.label = f"{self.firmware} · {suffix}"

    def close(self):
        with self.lock:
            self.native.close()

    def summary(self):
        return dict(id=self.device_id, label=self.label, transport=self.transport,
                    connected=True, firmware=self.firmware)

    def describe(self):
        transports = ["tcp", *(["usb"] if sys.platform.startswith("linux") else []), "simulation"]
        inputs, outputs, reads, writes, actions = self._features()
        return dict(
            connected=bool(self.firmware),
            label=self.label,
            firmware=self.firmware,
            inputs=inputs,
            outputs=outputs,
            transport=self.transport,
            transports=transports,
            reads=list(reads),
            readChannels=reads,
            writes=[*actions, *writes],
            target=self.target,
            deviceId=self.device_id,
            canQuit=True,
            bandCounts={c: 7 for c in outputs} if self.firmware in MINI_FIRMWARE else {},
        )

    def _features(self):
        return data.features(self.firmware, self.session) if self.firmware else ([], [], {}, {}, [])

    def _record(self, key, baseline, result):
        previous = self.snapshots.get(key)
        if not previous or previous[1] != baseline:
            self.sequence += 1
            self.snapshots[key] = (str(self.sequence), baseline)
        return dict(result, settings_version=self.snapshots[key][0])

    def _baseline(self, key, body):
        previous = self.snapshots.get(key)
        if not previous or previous[0] != body.get("settings_version"):
            raise HostError("The settings revision changed. Read the settings again.", 409)
        return previous[1]

    def _channel_status(self, mini=None, *, refresh=False):
        inputs, outputs, *_ = self._features()
        if mini:
            state = mini.channels
        else:
            state = self.session.read_channel_settings() if refresh else self.session.settings
        names = mini.names if mini else self.session.channel_names
        active = self.simulator.directory().active if self.simulator else self.session.active_preset
        raw_names = names if mini else self.session.channel_name_records
        rows = []
        for c in inputs + outputs:
            index = CHANNELS.index(c)
            name = names[index] if raw_names[index] is None else names[index] or ""
            rows.append(data.scalar(c, state[index], name))
        result = dict(channels=rows, preset_name=active.name if active else None)
        return self._record("status", (state, raw_names, active), result)

    def _meters(self):
        inputs, outputs, *_ = self._features()
        session = self.session
        meters = (
            session.read_meters(on_delayed=lambda: None) if session else [None] * (len(inputs) + len(outputs))
        )
        recorded_at = datetime.now(UTC).isoformat() if session else None
        rows = []
        for c, m in zip(inputs + outputs, meters, strict=True):
            row = dict(
                id=c,
                level_db=m.level_db if m else None,
                editor_level_db=m.editor_level_db if m else None,
                clip=m.clip if m else None,
                limiter_active=m.limiter if m else None,
            )
            if self.firmware == FIR_FIRMWARE and m and m.panel_limit is not None:
                row["output_dynamics"] = dict(overview_indicator=m.panel_limit)
            if c in outputs and m and (uses_classic_meters(self.firmware) or self.firmware in MINI_FIRMWARE):
                row["output_dynamics"] = dict(overview_indicator=m.panel_limit, compressor_active=m.compressor)
                if self.firmware in MINI_FIRMWARE:
                    row["limiter_active"] = m.panel_limit
            rows.append(row)
        result = dict(channels=rows, recorded_at=recorded_at)
        if self.firmware in MINI_FIRMWARE:
            signal, clip = (session.mini_input_flags if session else None) or (None, None)
            result.update(input_signal=signal, input_clip=clip)
        return result

    def _mini(self):
        return self.simulator.settings() if self.simulator else self.session.read_mini_settings()

    def read(self, op, query):
        inputs, outputs, reads, writes, actions = self._features()
        channel = query.get("channel")
        if op not in reads or (channel is not None and channel not in reads[op]):
            raise HostError("This read is unavailable for the selected device or channel.", 405)
        fw, s = self.firmware, self.session
        if op == "capabilities":
            targets = data.write_targets(s, writes)
            targets.setdefault("--set-mute", [])
            targets.setdefault("--set-gain", [])
            result = dict(
                write_channels=targets,
                preset_write="preset-store" in actions,
                fir_import_channels=[],
                link_edit="link-edit-apply" in actions,
            )
        elif op == "meters":
            result = self._meters()
            # A recall or verified link edit invalidates status across all tabs.
            # The next status read establishes the revision of the new snapshot.
            status = self.snapshots.get("status")
            result["settings_version"] = status[0] if status else str(self.sequence + 1)
        elif op in ("status", "channel-status"):
            mini = self._mini() if fw in MINI_FIRMWARE else None
            result = self._channel_status(mini, refresh=True)
            if op == "status":
                meters = self._meters()
                result.update({k: v for k, v in meters.items() if k != "channels"})
                for row, meter in zip(result["channels"], meters["channels"], strict=True):
                    row.update(meter)
        elif op in data.PRESETS:
            directory = self.simulator.directory() if self.simulator else s.read_presets()
            slots = directory.slots
            slot = directory.active.slot
            active_slot = slots[slot].label if slot is not None else None
            if op == "active-preset-slot":
                result = dict(slot=active_slot)
            elif op == "preset-name-json":
                selector = query["value"]
                name = directory.active.name if selector == "active" else self._slot(slots, selector).name
                result = dict(slot=selector, name=name or "")
            else:
                result = dict(
                    active_slot=active_slot,
                    active_name=directory.active.name or "",
                    slots=[dict(slot=p.label, name=p.name or "", available=p.occupied) for p in slots[1:]],
                )
            result = self._record("presets-json", directory, result)
            if self.simulator:
                result["simulation_revision"] = self.simulation.revision
        elif op == "fir-backup":
            try:
                name, coefficients = s.read_fir_backup(CHANNELS.index(channel))
            except DspError as error:
                if error.code == "fir_coefficients_unavailable":
                    raise HostError("The DSP has no readable FIR coefficients for this channel.", 409) from error
                raise
            result = dict(channel=channel, name=name, coefficients=coefficients)
        elif op == "fir-mode-json":
            mode = s.read_fir_mode(CHANNELS.index(channel))
            result = self._record((op, channel), mode, dict(channel=channel, mode=mode))
        elif op == "fir-json":
            states = dict(zip(outputs, s.read_fir_generators(), strict=True))
            rows = []
            for c, state in states.items():
                row = dict(channel=c)
                if state:
                    v = state.values
                    row.update(
                        type=v.kind,
                        window=data.WINDOWS[v.window] if v.window is not None else None,
                        hp_hz=v.high_pass_hz,
                        lp_hz=v.low_pass_hz,
                        taps=v.taps,
                    )
                rows.append(row)
            result = self._record(op, states, dict(outputs=rows))
        elif op.startswith("link-edit-"):
            groups = s.read_editable_link_groups()
            result = self._links(groups)
            result.update(
                endpoint=self._endpoint(), active_slot=s.active_preset.slot if s.active_preset else None
            )
            saved = self.plans.load(s.link_edit_endpoint)
            if saved and saved.firmware == fw:
                result["saved_plan"] = self._plan_view(saved)
        else:
            result = self._read_processing(op, channel, inputs, outputs)
        return {**result, "firmware": fw}

    @staticmethod
    def _slot(slots, selector):
        for slot in slots:
            if slot.label == selector:
                return slot
        raise HostError("Invalid preset slot")

    def _links(self, groups):
        inputs, outputs, *_ = self._features()

        def records(ids):
            return [data.link_row(c, groups[CHANNELS.index(c)]) for c in ids]

        return dict(inputs=records(inputs), outputs=records(outputs))

    def _read_processing(self, op, channel, inputs, outputs):
        s = self.session
        mini = self._mini() if self.firmware in MINI_FIRMWARE else None
        if op == "test-tone":
            tone = mini.tone if mini else s.read_test_tone()
            return self._record(op, tone, data.tone_row(self.firmware, tone))
        if op in ("links-json", "mini-links-json"):
            groups = mini.links if mini else s.read_link_groups()
            if op == "links-json":
                return self._links(groups)

            def bank(ids):
                first = CHANNELS.index(ids[0])
                selected = groups[first : first + len(ids)]
                return dict(
                    raw_masks=mini.link_words[first : first + len(ids)],
                    groups=[
                        [CHANNELS[i] for i in group.members]
                        for i, group in enumerate(selected, first)
                        if group and i == group.owner
                    ],
                )

            return dict(inputs=bank(inputs), outputs=bank(outputs))
        if op == "peq-json":
            index = CHANNELS.index(channel)
            bands = mini.peq[index - 4] if mini else s.read_peq(index)
            result = dict(
                channel=channel,
                bands=[data.peq_row(i, b) for i, b in enumerate(bands, 1)],
                global_bypass=next((b.global_bypassed for b in bands if b), None),
            )
            return self._record((op, channel), bands, result)
        if op == "matrix-json":
            states = dict(zip(outputs, mini.routes if mini else s.read_matrix(), strict=True))
            rows = []
            for c, row in states.items():
                points = []
                for i, source in enumerate(inputs):
                    points.append(
                        dict(
                            channel=source,
                            enabled=row[i] if mini else row.routes_input(i) if row else None,
                            gain_db=None if mini or not row else row.gains_db[i],
                        )
                    )
                rows.append(dict(channel=c, inputs=points))
            return self._record(op, states, dict(outputs=rows))
        if op == "crossovers-json":
            ids = self._features()[2][op]
            if mini:
                pairs = dict(zip(outputs, mini.crossovers, strict=True))
            else:
                crossovers = s.read_crossovers()
                pairs = {c: crossovers[CHANNELS.index(c)] for c in ids}
            links = self._links(mini.links if mini else s.read_link_groups())
            result = {
                bank: [data.crossover_row(c, pairs[c]) for c in ids if c in channels]
                for bank, channels in (("inputs", inputs), ("outputs", outputs))
            }
            result.update(input_links=links["inputs"], output_links=links["outputs"])
            return self._record(op, (pairs, links), result)
        bank = "inputs" if op in ("gates-json", "input-compressors-json") else "outputs"
        if op == "gates-json":
            items = mini.gates if mini else s.read_gates()
        elif op == "limiters-json":
            items = s.read_limiters()
        elif op in ("input-compressors-json", "output-compressors-json"):
            items = mini.compressors if mini else s.read_compressors()
        else:
            raise HostError("Unsupported DSP operation", 405)
        states = dict(zip(inputs if bank == "inputs" else outputs, items, strict=True))
        return self._record(
            op, states, {bank: [data.dynamics_row(c, state, bool(mini)) for c, state in states.items()]}
        )

    def _endpoint(self):
        host, port = self.session.link_edit_endpoint
        return f"{host}:{port}" if port else host

    def _plan_view(self, plan):
        token = sha256(repr(plan).encode()).hexdigest()
        result = dict(
            firmware=plan.firmware,
            endpoint=self._endpoint(),
            active_slot=plan.active_slot,
            operation=plan.edit.request.operation,
            members=[CHANNELS[i] for i in plan.edit.members],
            plan=token,
        )
        if plan.fir_taps is not None:
            result["fir_taps"] = plan.fir_taps
        return result

    def _link_edit(self, op, body):
        s = self.session
        saved = self.plans.load(s.link_edit_endpoint)
        if op == "link-edit-preview":
            if saved:
                raise HostError("Resolve the saved link change first.", 409)
            channels = tuple(CHANNELS.index(c) for c in body["channel"].split("+"))
            self.preview = s.plan_link_edit(body["value"], channels)
            return self._plan_view(self.preview)
        plan = saved or self.preview
        if not plan or plan.firmware != self.firmware or body.get("value") != self._plan_view(plan)["plan"]:
            raise HostError("This plan belongs to a different device or revision.", 409)
        if op == "link-edit-apply":
            if body.get("arg1") != "1":
                raise HostError("The link change requires explicit confirmation.")
            if not saved:
                self.plans.save(plan)
            s.apply_link_edit(plan, resume=bool(saved))
        self.plans.remove(s.link_edit_endpoint)
        self.preview = None
        self.snapshots.clear()
        return dict(ok=True, outcome="verified") if op == "link-edit-apply" else dict(ok=True)

    def write(self, op, body):
        inputs, _, _, channels, actions = self._features()
        c = body.get("channel")
        if op not in actions and c not in channels.get(op, ()):
            raise HostError("This change is unavailable for the selected device or channel.", 405)
        if op.startswith("link-edit-"):
            return self._link_edit(op, body)
        s = self.session
        if s and s.link_edit_endpoint and self.plans.load(s.link_edit_endpoint):
            raise HostError("Resolve the saved link change first.", 409)
        if self.simulator and op.startswith("simulation-"):
            return self._change_simulation(op, body)
        index = CHANNELS.index(c) if c else None
        v = body["value"]
        if op in data.SCALARS:
            baseline = self._baseline("status", body)
            if self.simulator:
                self.simulator.set_mute(toggle(v))
                self.simulation.revision += 1
            elif op == "name":
                checked(s.set_channel_name(index, v, baseline[1][index]))
            else:
                setters = {"phase": s.set_polarity, "mute": s.set_mute, "gain": s.set_gain, "delay": s.set_delay}
                if op == "phase":
                    value = toggle(v, "normal", "inverted")
                elif op == "mute":
                    value = toggle(v)
                elif op == "gain":
                    value = db_value(v, -60, 12, channel_gain=True)
                else:
                    value = number_parameter(v)
                try:
                    checked(setters[op](index, value, reviewed=baseline[0][index]))
                except DspError as exc:
                    if exc.code == "scalar_changed":
                        self.snapshots.pop("status", None)
                    raise
            current = self._channel_status(self._mini() if self.simulator else None)
            row = next(r for r in current["channels"] if r["id"] == c)
            return dict(
                ok=True,
                outcome="verified",
                settings_version=current["settings_version"],
                readback={"id": c, data.SCALARS[op]: row[data.SCALARS[op]]},
            )
        if op in ("test-tone-source", "test-tone-sine"):
            reviewed = self._baseline("test-tone", body)
            source = data.SOURCES.index(v) if op.endswith("source") else 3
            selector = None if op.endswith("source") else whole_number(v)
            try:
                tone = s.set_test_tone(source, selector, reviewed=reviewed)
            except DspError as exc:
                if exc.code == "test_tone_changed":
                    self.snapshots.pop("test-tone", None)
                raise
            current = self._record("test-tone", tone, data.tone_row(self.firmware, tone))
            return dict(
                ok=True, outcome="verified", readback=current, settings_version=current["settings_version"]
            )
        if op in ("preset-store", "preset-recall"):
            directory = self._baseline("presets-json", body)
            slot = self._slot(directory.slots, v)
            if v != "F00" and (slot.name or "") != body.get("arg2" if op == "preset-store" else "arg1"):
                raise HostError("The preset slot name changed.", 409)
            if op == "preset-recall":
                result = s.recall_preset(slot, reviewed_active=directory.active)
            else:
                result = s.store_preset(slot, body["arg1"], overwrite=slot.occupied, reviewed_active=directory.active)
            self.snapshots.pop("presets-json", None)
            checked(result)
            self.snapshots.clear()
            return dict(ok=True, outcome="verified")
        key = {
            "peq": ("peq-json", c),
            "fir-mode": ("fir-mode-json", c),
            "route": "matrix-json",
            "matrix-gain": "matrix-json",
            "gate": "gates-json",
            "limiter": "limiters-json",
            "crossover": "crossovers-json",
            "fir-generator": "fir-json",
            "output-compressor": "output-compressors-json",
            "input-compressor": "input-compressors-json",
        }[op]
        baseline = self._baseline(key, body)
        args = [body.get(f"arg{i}") for i in range(1, 7)]
        result = dict(ok=True, outcome="verified")
        if op == "peq":
            band = whole_number(v) - 1
            if not 0 <= band < len(baseline):
                raise HostError("Invalid EQ band")
            values = PeqValues(number_parameter(args[0]), db_value(args[2], -12, 12), number_parameter(args[1]), args[3], toggle(args[4]))
            checked(s.set_peq(index, band, values, baseline[band]))
        elif op == "fir-mode":
            checked(s.set_fir_mode(index, v, baseline))
        elif op == "route":
            members = [] if v == "off" else v.split("+")
            if len(set(members)) != len(members) or any(m not in inputs for m in members):
                raise HostError("Invalid routing input")
            mask = sum(1 << inputs.index(m) for m in members)
            checked(s.set_route(index, mask, baseline[c]))
        elif op == "matrix-gain":
            checked(s.set_matrix_gain(index, inputs.index(v), db_value(args[0], -60, 0), baseline[c]))
        elif op == "gate":
            values = GateValues(db_value(v, -90, 0), *map(whole_number, args[:3]))
            checked(s.set_gate(index, values, baseline[c]))
        elif op == "limiter":
            if self.firmware == FIR_FIRMWARE:
                ratio, attack, release, knee = map(whole_number, args[:4])
            else:
                # The fixed-ratio editor omits the ratio field.
                attack, release, knee = map(whole_number, args[:3])
                ratio = None
            checked(s.set_limiter(index, LimiterValues(db_value(v, -90, 20), ratio, attack, release, knee), baseline[c]))
        elif op.endswith("-compressor"):
            values = CompressorValues(
                db_value(v, -90, 20),
                *map(whole_number, args[:4]),
                number_parameter(args[4]) if args[4] is not None else None,
                whole_number(args[5]) if args[5] is not None else None,
            )
            checked(s.set_compressor(index, values, baseline[c]))
        elif op == "crossover":
            side = ("hp", "lp").index(v)
            checked(
                s.set_crossover(
                    index, side, number_parameter(args[0]), CROSSOVER_MODES.index(args[1].upper()), baseline[0][c]
                )
            )
            result["readback"] = data.crossover_row(c, s.crossovers[index])
        elif op == "fir-generator":
            values = FirGeneratorValues(
                v, data.WINDOWS.index(args[0]), number_parameter(args[1]), number_parameter(args[2]), whole_number(args[3])
            )
            checked(s.set_fir_generator(index, values, baseline[c]))
        self.snapshots.pop(key, None)
        return result

    def _change_simulation(self, op, body):
        sim = self.simulator
        version = self.simulation.revision
        if str(version) != str(body.get("revision")):
            raise HostError("The simulated configuration changed.", 409)
        slot = self._slot(sim.directory().slots, body["slot"])
        if op == "simulation-store":
            sim.store(slot.number, body["name"], slot if slot.occupied else None)
        else:
            sim.recall(slot.number)
        self.simulation.revision += 1
        self.snapshots.clear()
        return dict(ok=True, outcome="verified", simulation_revision=version + 1)


class BrowserHost:
    def __init__(self, plans=None):
        self.plans = plans or LinkEditStore()
        self.lock = RLock()
        self.devices = {}
        self.opening = set()
        self.closing = set()
        self.simulations = {}
        self.selected = BrowserDevice(self.plans)
        self.identity = secrets.token_hex(16)

    @property
    def session(self):
        return self.selected.session

    @staticmethod
    def list_targets(transport):
        if transport == "simulation":
            return [dict(id=f, label=f) for f in MINI_FIRMWARE]
        if transport == "usb":
            return [dict(id=d.path, label=f"{d.name} ({d.path})", accessible=d.accessible)
                    for d in list_usb_devices()]
        return []

    def list_devices(self):
        return [device.summary() for device in self.devices.values()]

    def device(self, device_id):
        if not isinstance(device_id, str) or device_id not in self.devices:
            raise HostError("The DSP is not connected.", 404)
        return self.devices[device_id]

    def select(self, device_id):
        self._select(self.device(device_id))
        return self.describe()

    def _select(self, device):
        if self.selected is not device:
            # Returning to an open device requires a fresh browser binding.
            self.selected = device
            self.identity = secrets.token_hex(16)

    def connect(self, options, *, authorize=None):
        transport = options.get("transport")
        label = options.get("label", "")
        if not isinstance(label, str):
            raise HostError("Expected a device name")
        label = label.strip()
        target = dict(transport=transport)
        if transport == "tcp":
            try:
                address = options["address"]
                if not isinstance(address, str):
                    raise ValueError
                address = str(ip_address(address))
            except ValueError as exc:
                raise DspError("invalid_address") from exc
            port = int(options.get("port") or 9761)
            target.update(address=address, port=port)
            key = transport, address, port
        elif transport == "usb":
            target["id"] = options["id"]
            key = transport, usb_endpoint(target["id"]) or target["id"]
        elif transport == "simulation":
            firmware = options.get("id")
            if firmware not in MINI_FIRMWARE:
                raise HostError("Select a Mini simulation model")
            target["id"] = firmware
            key = transport, firmware, label
        else:
            raise HostError("Unknown DSP transport")
        if label:
            target["label"] = label
        device_id = sha256(repr(key).encode()).hexdigest()
        with self.lock:
            if authorize:
                authorize()
            if device_id in self.devices:
                if label:
                    self.devices[device_id].label = label
                    self.devices[device_id].target = target
                return self.select(device_id)
            if device_id in self.opening or device_id in self.closing:
                raise HostError("The DSP connection is changing. Try again.", 409)
            simulation = None
            if transport == "simulation":
                simulation = self.simulations.get(device_id)
                if simulation is None:
                    simulation = self.simulations[device_id] = SimulationState(MiniPresetSimulation(firmware))
            self.opening.add(device_id)
        device = BrowserDevice(self.plans, device_id, label, simulation)
        try:
            device.open(target)
            with self.lock:
                if authorize:
                    authorize()
                self.devices[device_id] = device
                self._select(device)
                return self.describe()
        except BaseException:
            device.close()
            raise
        finally:
            with self.lock:
                self.opening.remove(device_id)

    def forget(self, device):
        removed = self.devices.get(device.device_id) is device
        if removed:
            del self.devices[device.device_id]
            self.closing.add(device.device_id)
        if self.selected is device:
            self._select(next(iter(self.devices.values()), None) or BrowserDevice(self.plans))
        return removed

    def close(self, device):
        try:
            device.close()
        finally:
            with self.lock:
                self.closing.discard(device.device_id)

    def disconnect(self, *, authorize=None):
        with self.lock:
            if authorize:
                authorize()
            device = self.selected
            self.forget(device)
            result = self.describe()
        self.close(device)
        return result

    def forget_all(self):
        devices = list(self.devices.values())
        self.closing.update(self.devices)
        self.devices.clear()
        self._select(BrowserDevice(self.plans))
        return devices

    def describe(self):
        return dict(self.selected.describe(), identity=self.identity)

    def read(self, op, query):
        return self.selected.read(op, query)

    def write(self, op, body):
        return self.selected.write(op, body)
