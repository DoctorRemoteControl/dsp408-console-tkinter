"""Checked channel link edit plans and their saved readback evidence."""

import json
import os
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
from struct import unpack_from
from tempfile import NamedTemporaryFile

from .protocol import (
    BLOCK_SIZE, CHANNELS, CLASSIC_FIRMWARE, CLASSIC_PROFILE, CLASSIC_READ_ONLY_FIRMWARE, COMPACT_METER_LAYOUTS,
    FIR_FIRMWARE, FIR_LINK_READ_ONLY_FIRMWARE, FIR_PROFILE, FIRST_OUTPUT, MINI_CHANNEL_COUNT, MINI_FIRMWARE, MINI_LAST_BLOCK,
    DspError, LinkGroup,
    channel_link_addresses, compact_mute_address, decode_link_bank, meter_channel_indices, read_word,
)

FIR_TAP_LIMIT = 4096
LAN_LINK_EDIT_FIRMWARES = (CLASSIC_FIRMWARE, CLASSIC_READ_ONLY_FIRMWARE, FIR_LINK_READ_ONLY_FIRMWARE, *COMPACT_METER_LAYOUTS)
Endpoint = tuple[str, int]


def supports_link_edit(firmware: str, *, usb: bool) -> bool:
    return firmware in (MINI_FIRMWARE if usb else LAN_LINK_EDIT_FIRMWARES)


@dataclass(frozen=True)
class LinkEditLayout:
    channels: tuple[int, ...]
    addresses: tuple[int, ...]
    block_count: int
    input_count: int
    input_copy_size: int
    output_copy_size: int
    shared: int
    fir: bool = False
    mini: bool = False

    @property
    def max_slot(self) -> int:
        if self.mini:
            return 30
        return 19 if self.fir else 20

    @property
    def mask_blocks(self) -> tuple[int, ...]:
        return tuple(sorted({end // BLOCK_SIZE for address in self.addresses for end in (address, address + 1)}))

    def masks(self, blocks: dict[int, bytes]) -> tuple[int, ...]:
        masks = tuple(read_word(address, blocks) for address in self.addresses)
        if None in masks:
            raise DspError("invalid_block")
        return masks

    def groups(self, masks: tuple[int, ...]) -> tuple[LinkGroup | None, ...]:
        inputs = decode_link_bank(masks[:self.input_count], 0) or (None,) * self.input_count
        outputs = decode_link_bank(masks[self.input_count:], FIRST_OUTPUT) or (None,) * (len(masks) - self.input_count)
        return (*inputs, *((None,) * (FIRST_OUTPUT - self.input_count)), *outputs,
                *((None,) * (len(CHANNELS) - len(self.channels) - FIRST_OUTPUT + self.input_count)))

    def bit(self, selector: int) -> int:
        return 1 << (selector if selector < self.input_count else selector - self.input_count)

    def projected_fir_taps(self, masks: tuple[int, ...], data: bytes) -> int | None:
        if not self.fir:
            return None
        total = active_fir_taps(masks, data)
        if total > FIR_TAP_LIMIT:
            raise DspError("link_edit_budget", str(total))
        return total


FIR_LINK_LAYOUT = LinkEditLayout(tuple(range(len(CHANNELS))),
                                 channel_link_addresses(FIR_FIRMWARE, 0) + channel_link_addresses(FIR_FIRMWARE, FIRST_OUTPUT),
                                 FIR_PROFILE.block_count, FIRST_OUTPUT, 128, 88, 1432, fir=True)


def link_edit_layout(firmware: str) -> LinkEditLayout:
    if firmware in MINI_FIRMWARE:
        addresses = (*range(38, 38 + 24 * FIRST_OUTPUT, 24), *range(184, 184 + 74 * FIRST_OUTPUT, 74))
        return LinkEditLayout(tuple(range(MINI_CHANNEL_COUNT)), addresses, MINI_LAST_BLOCK + 1,
                              FIRST_OUTPUT, 14, 62, 408, mini=True)
    if firmware not in LAN_LINK_EDIT_FIRMWARES:
        raise DspError("read_only")
    if firmware == FIR_LINK_READ_ONLY_FIRMWARE:
        return FIR_LINK_LAYOUT
    outputs = channel_link_addresses(firmware, FIRST_OUTPUT)
    compact = COMPACT_METER_LAYOUTS.get(firmware)
    if compact is not None:
        return LinkEditLayout(meter_channel_indices(firmware), (154, 294) + outputs, compact.block_count,
                              2, 130, 84, compact_mute_address(firmware))
    inputs = channel_link_addresses(firmware, 0)
    return LinkEditLayout(tuple(range(len(CHANNELS))), inputs + outputs, CLASSIC_PROFILE.block_count,
                          4, 130, 84, 1408)


def active_fir_taps(masks: tuple[int, ...], data: bytes | bytearray) -> int:
    return sum(mask.bit_count() * consumed_fir_taps(selector, data)
               for selector, mask in enumerate(masks) if mask)


def consumed_fir_taps(selector: int, data: bytes | bytearray) -> int:
    if selector < FIRST_OUTPUT:
        taps, bypass = unpack_from("<HH", data, 142 + 138 * selector)
        return 0 if bypass else taps
    record = 568 + 108 * (selector - FIRST_OUTPUT)
    kind = data[record + 28]
    mode, = unpack_from("<H", data, record + 18)
    if mode == 0 or kind == 0:
        return 0
    taps, = unpack_from("<H", data, record + 34)
    return taps if kind == 4 else 256 + 32 * taps


@dataclass(frozen=True)
class LinkEditRequest:
    operation: str
    selected: tuple[int, ...]


@dataclass(frozen=True)
class LinkEdit:
    request: LinkEditRequest
    before: tuple[int, ...]
    members: tuple[int, ...]
    rows: tuple[tuple[int, int], ...]

    @classmethod
    def prepare(cls, layout: LinkEditLayout, request: LinkEditRequest, before: tuple[int, ...]) -> "LinkEdit":
        if len(before) != len(layout.channels):
            raise DspError("link_edit_groups_invalid")
        groups = layout.groups(before)
        if any(groups[channel] is None for channel in layout.channels):
            raise DspError("link_edit_groups_invalid")
        if any(type(channel) is not int or channel not in layout.channels for channel in request.selected):
            raise DspError("link_edit_selection")
        members = tuple(sorted(set(request.selected)))
        if request.operation == "create":
            if (len(members) < 2 or len(members) != len(request.selected)
                    or members[0] < FIRST_OUTPUT <= members[-1]
                    or any(groups[channel].members != (channel,) for channel in members)):
                raise DspError("link_edit_selection")
            selectors = tuple(layout.channels.index(channel) for channel in members)
            rows = ((selectors[0], sum(layout.bit(selector) for selector in selectors)),
                    *((selector, 0) for selector in selectors[1:]))
        elif request.operation == "dissolve":
            if len(request.selected) != 1 or len(groups[members[0]].members) < 2:
                raise DspError("link_edit_selection")
            members = groups[members[0]].members
            selectors = tuple(layout.channels.index(channel) for channel in members)
            rows = tuple((selector, layout.bit(selector)) for selector in selectors)
        else:
            raise DspError("link_edit_selection")
        return cls(request, before, members, rows)

    def masks_after(self, steps: int) -> tuple[int, ...]:
        result = list(self.before)
        for selector, mask in self.rows[:steps]:
            result[selector] = mask
        return tuple(result)

    def progress(self, observed: tuple[int, ...]) -> int:
        for step in range(len(self.rows) + 1):
            if self.masks_after(step) == observed:
                return step
        raise DspError("link_edit_stale")

    def stable_hash(self, layout: LinkEditLayout, data: bytes) -> str:
        stable = bytearray(data)
        for selector, _ in self.rows:
            address = layout.addresses[selector]
            stable[address:address + 2] = bytes(2)
        if self.request.operation == "create":
            for selector, _ in self.rows[1:]:
                address = layout.addresses[selector]
                output = selector >= layout.input_count
                bit = layout.bit(selector)
                # The native handler copies only the processing span before the link word.
                size = layout.output_copy_size if output else layout.input_copy_size
                stable[address - size:address] = bytes(size)
                stable[layout.shared + 2 * output] &= ~bit
                if layout.mini:
                    if output:
                        bypass = 412 + 2 * (selector - layout.input_count)
                        stable[bypass:bypass + 2] = bytes(2)
                        stable[428] &= ~bit
                    continue
                bypass = layout.shared + 4 + 2 * selector
                stable[bypass:bypass + 2] = bytes(2)
                if layout.fir:
                    name = 1460 + 8 * selector
                    stable[name:name + 8] = bytes(8)
                else:
                    peq_global = layout.shared + 10 + 2 * len(layout.channels)
                    stable[peq_global + 2 * output] &= ~bit
                    if not output:
                        stable[peq_global + 4] &= ~bit
        return sha256(stable).hexdigest()


@dataclass(frozen=True)
class LinkEditPlan:
    edit: LinkEdit
    firmware: str
    endpoint: Endpoint
    active_slot: int
    snapshot_hash: str
    stable_hash: str
    fir_taps: int | None


class LinkEditStore:
    """Hold confirmed plans by device endpoint, including across an application restart."""

    def __init__(self, root: Path | None = None):
        if root is None:
            state_home = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local" / "state")
            root = state_home / "dsp408-console-tkinter" / "link-edits"
        self.root = root

    def path(self, endpoint: Endpoint) -> Path:
        return self.root / (sha256(json.dumps(endpoint).encode()).hexdigest() + ".json")

    def save(self, plan: LinkEditPlan) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        data = {
            "version": 1,
            "firmware": plan.firmware,
            "endpoint": plan.endpoint,
            "active_slot": plan.active_slot,
            "operation": plan.edit.request.operation,
            "selected": plan.edit.request.selected,
            "before": plan.edit.before,
            "snapshot_hash": plan.snapshot_hash,
            "stable_hash": plan.stable_hash,
            "fir_taps": plan.fir_taps,
        }
        with NamedTemporaryFile(mode="w", encoding="utf-8", dir=self.root, delete=False) as temporary:
            source = Path(temporary.name)
            try:
                json.dump(data, temporary)
                temporary.flush()
                os.fsync(temporary.fileno())
                temporary.close()
                # Install a complete plan exclusively. Another app instance may already own one.
                os.link(source, self.path(plan.endpoint))
            finally:
                source.unlink(missing_ok=True)

    def load(self, endpoint: Endpoint) -> LinkEditPlan | None:
        try:
            raw = self.path(endpoint).read_text(encoding="utf-8")
            data = json.loads(raw)
            firmware = data["firmware"]
            layout = link_edit_layout(firmware)
            slot = data["active_slot"]
            hashes = (data["snapshot_hash"], data["stable_hash"])
            masks = tuple(data["before"])
            taps = data["fir_taps"]
            if (data["version"] != 1 or tuple(data["endpoint"]) != endpoint
                    or type(slot) is not int or not 0 <= slot <= layout.max_slot
                    or any(type(mask) is not int or not 0 <= mask <= 255 for mask in masks)
                    or any(len(value) != 64 or len(bytes.fromhex(value)) != 32 for value in hashes)
                    or (layout.fir and (type(taps) is not int or not 0 <= taps <= FIR_TAP_LIMIT))
                    or (not layout.fir and taps is not None)):
                raise ValueError("Invalid link edit evidence")
            request = LinkEditRequest(data["operation"], tuple(data["selected"]))
            return LinkEditPlan(LinkEdit.prepare(layout, request, masks), firmware, endpoint, slot, *hashes, taps)
        except FileNotFoundError:
            return None
        except (DspError, OSError, KeyError, ValueError, TypeError) as exc:
            raise DspError("link_edit_storage") from exc

    def remove(self, endpoint: Endpoint) -> None:
        self.path(endpoint).unlink(missing_ok=True)
