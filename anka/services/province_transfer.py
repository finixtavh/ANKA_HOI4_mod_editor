"""Stage a province move and its province-specific history before writing any file."""
from __future__ import annotations

import re
from copy import deepcopy
from pathlib import Path

from ..core.pdx import Block, Scalar, dumps, parse
from .state_service import StateDef
from .workspace_paths import atomic_write, safe_path

_DATE = re.compile(r"\d+\.\d+\.\d+(?:\.\d+)?")


def plan_transfer(context, states, regions, pids, target_id):
    infos = {st.id: st for st in states.list_states()}
    target = infos.get(target_id)
    if target is None:
        raise ValueError(f"State #{target_id} no longer exists.")
    selected = set(pids)
    sources = {st.id: selected.intersection(st.provinces) for st in infos.values() if st.id != target_id}
    sources = {sid: moved for sid, moved in sources.items() if moved}
    moved = (selected - set(target.provinces)).union(*sources.values())
    if not moved:
        return {}, {}, 0, False

    root = context.mod.path.resolve()
    before, after = {}, {}

    def stage(file, updated):
        rel = file.relative_to(file.parents[2])
        path = safe_path(root, rel)
        before[str(path)] = path.read_bytes() if path.is_file() else None
        after[str(path)] = dumps(updated).encode("utf-8")

    def read(info):
        source = parse(info.file.read_text(encoding="utf-8-sig"), recover=False)
        block = source.get_block("state")
        if block is None:
            raise ValueError(f"{info.file.name} does not contain a state.")
        state = StateDef(block)
        if state.id != info.id or state.provinces != info.provinces:
            raise ValueError(f"State #{info.id} changed on disk. Reopen Map before moving these provinces.")
        return source, state

    target_root, destination = read(target)
    for sid, selected_here in sources.items():
        donor_root, donor = read(infos[sid])
        remaining = [pid for pid in donor.provinces if pid not in selected_here]
        if not remaining:
            raise ValueError(f"This move would leave state #{sid} empty. Leave at least one province in it.")
        donor.set_provinces(remaining)
        history = donor.block.get_block("history")
        if history is not None:
            taken = _take_history(history, selected_here)
            if taken.items:
                target_history = destination.block.get_block("history")
                if target_history is None:
                    destination.block.add("history", taken)
                else:
                    _merge_history(target_history, taken)
        stage(infos[sid].file, donor_root)
    destination.set_provinces(list(dict.fromkeys([*destination.provinces, *sorted(moved)])))
    stage(target.file, target_root)

    region_changes = _stage_regions(regions, set(target.provinces), moved, stage)
    return before, after, len(moved), region_changes


def _take_history(source, pids):
    """Extract buildings and victory points, keeping any date blocks they use."""
    moved = Block()
    for pair in list(source.pairs()):
        block = pair.value
        if not isinstance(block, Block):
            continue
        if _DATE.fullmatch(pair.key):
            branch = _take_history(block, pids)
            if branch.items:
                moved.add(pair.key, branch)
        elif pair.key == "victory_points":
            points = block.items
            if len(points) % 2 or any(not isinstance(point, Scalar) for point in points):
                continue
            transferred, remaining = [], []
            for pid, value in zip(points[::2], points[1::2]):
                (transferred if pid.as_int() in pids else remaining).extend((pid, value))
            if transferred:
                moved.add(pair.key, Block(transferred))
                if remaining:
                    block.items = remaining
                else:
                    source.items.remove(pair)
        elif pair.key == "buildings":
            taken = [p for p in block.pairs() if isinstance(p.value, Block)
                     and p.key.isdigit() and int(p.key) in pids]
            if taken:
                moved.add(pair.key, Block(taken))
                block.items = [item for item in block.items if item not in taken]
    return moved


def _merge_history(target, moved):
    for pair in moved.pairs():
        if pair.key == "buildings":
            existing = target.get_block(pair.key)
            if existing is not None:
                for record in pair.value.pairs():
                    if existing.has(record.key):
                        raise ValueError(f"Conflicting building history already exists for province #{record.key}.")
                    existing.items.append(record)
                continue
        elif pair.key == "victory_points":
            existing = target.get_block(pair.key)
            if existing is not None:
                existing.items.extend(pair.value.items)
                continue
        elif _DATE.fullmatch(pair.key):
            existing = target.get_block(pair.key)
            if existing is not None:
                _merge_history(existing, pair.value)
                continue
        target.items.append(pair)


def _stage_regions(regions, target_pids, moved, stage):
    relevant = target_pids | moved
    matches = []
    for ref in regions.list_docs():
        doc = regions.load(ref)
        if relevant.intersection(doc.members):
            matches.append(doc)
    destinations = [doc for doc in matches if target_pids.intersection(doc.members)]
    if not destinations:
        destinations = matches
    if not destinations:
        return False
    if len(destinations) != 1:
        raise ValueError("The destination state's strategic region is ambiguous. Assign it a single region first.")
    target = destinations[0]
    changed = False
    for doc in matches:
        members = doc.members
        if doc is target:
            updated = members + sorted(moved.difference(members))
        else:
            updated = [pid for pid in members if pid not in moved]
        if updated != members:
            edited = deepcopy(doc)
            edited.set_members(updated)
            stage(doc.ref.path, edited.root)
            changed = True
    return changed


def apply_map_files(context, snapshot, *, expected=None):
    """Apply a group of mod file changes and roll back completed writes on failure."""
    root = context.mod.path.resolve()
    entries = {}
    for filename, data in snapshot.items():
        path = safe_path(root, Path(filename).absolute().relative_to(root))
        original = path.read_bytes() if path.exists() else None
        if expected is not None and original != expected[filename]:
            raise ValueError(f"{path.name} changed on disk. Reopen Map before trying again.")
        entries[path] = (original, data.encode("utf-8") if isinstance(data, str) else data)

    def write(path, data):
        if data is None:
            path.unlink(missing_ok=True)
        else:
            path.parent.mkdir(parents=True, exist_ok=True)
            atomic_write(path, data=data)

    completed = []
    try:
        for path, (original, data) in entries.items():
            if original != data:
                write(path, data)
                completed.append(path)
    except OSError as exc:
        for path in reversed(completed):
            try:
                write(path, entries[path][0])
            except OSError as rollback:
                raise OSError(f"{exc}\nCould not restore {path.name}: {rollback}") from exc
        raise
