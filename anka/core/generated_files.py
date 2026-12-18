"""Neutral file names for generated content without accidental game overrides."""
from __future__ import annotations

from itertools import count
from pathlib import Path


def generated_path(mod_root: Path, relative: str | Path, lower_roots=(), *,
                   unique: bool = False) -> Path:
    """Pick an additive mod path, reusing a mod-only file unless asked for a new one."""
    path = Path(relative)
    if path.anchor or not path.name or ".." in path.parts:
        raise ValueError(f"Expected a mod-relative filename: {relative}")

    def names(root):
        parent = root / path.parent
        return {p.name.casefold(): p for p in parent.iterdir()} if parent.is_dir() else {}

    lower_names = set()
    for root in lower_roots:
        lower_names.update(names(root))
    local = names(mod_root)
    stem = path.stem
    base, loc_marker, language = stem.rpartition("_l_") if path.suffix == ".yml" else ("", "", "")
    for i in count(1):
        if i == 1:
            name = path.name
        elif loc_marker:
            name = f"{base}_{i}{loc_marker}{language}{path.suffix}"
        else:
            name = f"{stem}_{i}{path.suffix}"
        key = name.casefold()
        if key in lower_names:
            continue
        existing = local.get(key)
        if existing is None:
            return mod_root / path.with_name(name)
        if not unique and existing.is_file():
            return existing
