"""Pure, exact-ID allocation previews for one explicitly supplied land group.

This module neither discovers groups nor reads, stages, copies or overwrites files.
The caller supplies the authoritative group membership and freezes the actual audio
sources separately before applying an approved plan through an audio transaction.
IDs are opaque and case-sensitive; no stem, filename or suffix inference is used.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Optional, Tuple


@dataclass(frozen=True)
class AllocationAssignment:
    source_slot_id: str
    target_slot_id: str
    target_index: int
    action: str  # fill, keep (same source slot), or overwrite

    @property
    def requires_overwrite(self) -> bool:
        return self.action == "overwrite"


@dataclass(frozen=True)
class AllocationPlan:
    group_id: str
    mode: str
    slot_ids: Tuple[str, ...]
    source_slot_ids: Tuple[str, ...]
    occupied_slot_ids: Tuple[str, ...]
    assignments: Tuple[AllocationAssignment, ...]
    preserved_slot_ids: Tuple[str, ...]
    requires_overwrite_confirmation: bool

    @property
    def preview(self) -> Tuple[Tuple[str, str], ...]:
        """Ordered (source slot, target slot) pairs, including explicit no-ops."""
        return tuple((row.source_slot_id, row.target_slot_id) for row in self.assignments)


def _identifier(value: object, label: str) -> str:
    if not isinstance(value, str) or not value.strip() or "\x00" in value:
        raise ValueError("{} 必须是非空稳定 ID。".format(label))
    return value


def _identifiers(values: Iterable[str], label: str, *, ordered: bool) -> Tuple[str, ...]:
    if isinstance(values, (str, bytes, Mapping)) or (
        ordered and not isinstance(values, Sequence)
    ):
        raise ValueError("{} 必须是{} ID 集合。".format(label, "有序的" if ordered else "明确的"))
    try:
        result = tuple(_identifier(value, label) for value in values)
    except TypeError as exc:
        raise ValueError("{} 必须是 ID 集合。".format(label)) from exc
    if len(result) != len(set(result)):
        raise ValueError("{} 含重复 ID。".format(label))
    return result


def _average_sources(
    slots: Tuple[str, ...], sources: Tuple[str, ...]
) -> Tuple[str, ...]:
    """Retain the legacy three-slot buckets, without its IO/hash normalizer.

    Each source first claims its original bucket. Sources sharing that bucket are
    displaced, in supplied source order, into the first empty buckets. Remaining
    buckets use sources[bucket_index % source_count], not a new flat round-robin.
    """
    if len(slots) < 9 or len(slots) % 3:
        raise ValueError("平均分配要求至少 9 个槽位且数量为 3 的倍数；请明确选择普通补空。")
    bucket_count = len(slots) // 3
    if len(sources) > bucket_count:
        raise ValueError("独立来源数超过三元目标桶数，不能平均分配。")
    indexes = {slot: index for index, slot in enumerate(slots)}
    assigned = {}
    displaced = []
    for source in sources:
        original_bucket = indexes[source] // 3
        if original_bucket not in assigned:
            assigned[original_bucket] = source
        else:
            displaced.append(source)
    empty = [index for index in range(bucket_count) if index not in assigned]
    for source, bucket_index in zip(displaced, empty):
        assigned[bucket_index] = source
    for bucket_index in range(bucket_count):
        if bucket_index not in assigned:
            assigned[bucket_index] = sources[bucket_index % len(sources)]
    return tuple(assigned[index // 3] for index in range(len(slots)))


def build_allocation_plan(
    group_id: str,
    slot_ids: Sequence[str],
    source_slot_ids: Sequence[str],
    occupied: Iterable[str],
    *,
    mode: str = "fill",
    owner_by_slot: Optional[Mapping[str, str]] = None,
) -> AllocationPlan:
    """Return an immutable preview; this function never applies an allocation.

    ``fill`` preserves every occupied slot and cycles supplied sources over empty
    targets (123123). ``rearrange`` cycles over all slots. ``average`` previews all
    slots using the legacy three-slot bucket policy. The latter two modes flag
    any occupied target receiving a different source for overwrite confirmation.
    A ``keep`` assignment is a same-slot no-op, not a request to copy onto itself.

    Sources must be occupied members of the supplied exact group. When an
    authoritative owner map is available, all member IDs must explicitly belong
    to group_id in that map. Without it, membership is defined solely by slot_ids;
    global ownership cannot be inferred from an opaque ID.
    """
    group = _identifier(group_id, "分组")
    slots = _identifiers(slot_ids, "槽位", ordered=True)
    sources = _identifiers(source_slot_ids, "来源槽位", ordered=True)
    occupied_ids = _identifiers(occupied, "已有槽位", ordered=False)
    if not slots:
        raise ValueError("分组没有槽位。")
    if not sources:
        raise ValueError("至少需要一个明确的来源槽位。")
    members = set(slots)
    for label, ids in (("来源槽位", sources), ("已有槽位", occupied_ids)):
        unknown = [value for value in ids if value not in members]
        if unknown:
            raise ValueError("{} 不属于当前分组：{}".format(label, ", ".join(unknown)))
    occupied_set = set(occupied_ids)
    if not set(sources).issubset(occupied_set):
        raise ValueError("来源槽位必须在已有槽位快照中。")
    if owner_by_slot is not None:
        if not isinstance(owner_by_slot, Mapping):
            raise ValueError("槽位归属必须是明确的映射。")
        invalid = [slot for slot in slots if owner_by_slot.get(slot) != group]
        if invalid:
            raise ValueError("槽位归属缺失或跨组：{}".format(", ".join(invalid)))
    if mode not in ("fill", "rearrange", "average"):
        raise ValueError("未知分配模式：{}".format(mode))

    if mode == "average":
        target_sources = _average_sources(slots, sources)
        targets = tuple(enumerate(slots))
    else:
        targets = tuple(
            (index, slot) for index, slot in enumerate(slots)
            if mode == "rearrange" or slot not in occupied_set
        )
        target_sources = tuple(sources[index % len(sources)] for index in range(len(targets)))

    assignments = []
    for (target_index, target), source in zip(targets, target_sources):
        action = "keep" if source == target else "overwrite" if target in occupied_set else "fill"
        assignments.append(AllocationAssignment(source, target, target_index, action))
    frozen_assignments = tuple(assignments)
    kept = {row.target_slot_id for row in frozen_assignments if row.action == "keep"}
    preserved = tuple(
        slot for slot in slots
        if slot in occupied_set and (mode == "fill" or slot in kept)
    )
    return AllocationPlan(
        group, mode, slots, sources,
        tuple(slot for slot in slots if slot in occupied_set),
        frozen_assignments, preserved,
        any(row.requires_overwrite for row in frozen_assignments),
    )


_CREW_TRACK_SYNC_COMMON = (
    "armor_breached", "fire", "fire_engine", "fire_extinguished", "fire_fighting_compartment",
    "fire_munition_compartment", "damaged", "weve_been_hit",
)
_CREW_TRACK_SYNC_ROLES = ("driver", "gunner", "loader")
_CREW_TRACK_SYNC_STATES = ("stunned", "unconscious")
_CREW_TRACK_SYNC_VARIANTS = (1, 2, 3)
CREW_TRACK_SYNC_EVENTS = (*_CREW_TRACK_SYNC_COMMON, *_CREW_TRACK_SYNC_STATES)


def crew_track_sync_slots(rows, *, event=None):
    """Use exact catalog slots; unrelated fire/damage events do not match."""
    by_file = {(row["group_id"], row["filename"]): row for row in rows}
    slots = {}
    for role in _CREW_TRACK_SYNC_ROLES:
        events = (*(name for name in _CREW_TRACK_SYNC_COMMON if event in (None, name)),
                  *(f"{other}_{state}" for other in _CREW_TRACK_SYNC_ROLES if other != role
                    for state in _CREW_TRACK_SYNC_STATES if event in (None, state)))
        for slot_event in events:
            for variant in _CREW_TRACK_SYNC_VARIANTS:
                row = by_file.get((f"crew:{role}", f"voice_message_{role}_{slot_event}_v{variant}.wav"))
                if row is not None:
                    slots[role, slot_event, variant] = row
    return slots


def plan_crew_track_sync(slots, ready_ids, *, gunner_source_order):
    def eligible_pair(role, state, variant):
        names = [other for other in _CREW_TRACK_SYNC_ROLES if other != role]
        rows = tuple(slots.get((role, f"{other}_{state}", variant)) for other in names)
        if all(row is not None and row["item_id"] in ready_ids for row in rows):
            return zip(names, rows)
        return None

    for variant in _CREW_TRACK_SYNC_VARIANTS:
        for event in _CREW_TRACK_SYNC_COMMON:
            source = slots.get(("driver", event, variant))
            if source is None or source["item_id"] not in ready_ids:
                continue
            for role in ("gunner", "loader"):
                target = slots.get((role, event, variant))
                if target is not None and not target.get("current_audio"):
                    yield source, target
        for state in _CREW_TRACK_SYNC_STATES:
            for target_role, source_roles in (("loader", ("driver",)), ("gunner", gunner_source_order)):
                for source_role in source_roles:
                    pair = eligible_pair(source_role, state, variant)
                    if pair is None:
                        continue
                    # The source and target viewpoints exchange roles; the third member stays unchanged.
                    mapped = [(source, slots.get((target_role,
                               f"{source_role if other == target_role else other}_{state}", variant)))
                              for other, source in pair]
                    if all(target is not None for _, target in mapped):
                        yield from ((source, target) for source, target in mapped if not target.get("current_audio"))
                        break
