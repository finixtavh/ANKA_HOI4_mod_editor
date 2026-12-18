"""Layered script documents for HOI4's autonomy, BoP and setup databases."""
from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

from lark import Tree

from ..core.pdx import Block, Scalar, parse, parse_file
from ..core.pdx.source import pair_key, pairs, source_tree
from .workspace_paths import atomic_write, safe_path

FOLDERS = {
    "autonomy": "common/autonomous_states",
    "balance_of_power": "common/bop",
    "static_modifiers": "common/modifiers",
    "bookmarks": "common/bookmarks",
    "game_rules": "common/game_rules",
    "technology_sharing": "common/technology_sharing",
}
_ID = re.compile(r"[A-Za-z0-9_]+")


@dataclass(frozen=True)
class DefinitionFile:
    path: Path
    relative: str
    source: str
    editable: bool


@dataclass(frozen=True)
class DefinitionEntry:
    name: str
    start: int
    end: int


class MechanicsService:
    def __init__(self, context, kind):
        self.context, self.kind = context, kind
        self.folder = FOLDERS[kind]

    def files(self, include_game=False) -> list[DefinitionFile]:
        files = {}
        for root, editable in self.context.override_layers(self.folder):
            if not editable and root == self.context.game_path and not include_game:
                continue
            source = "Mod" if editable else ("Base game" if root == self.context.game_path
                                              else root.name)
            for path in sorted((root / self.folder).glob("*.txt")):
                if path.is_file():
                    rel = path.relative_to(root).as_posix()
                    files[rel.casefold()] = DefinitionFile(path, rel, source, editable)
        return sorted(files.values(), key=lambda r: (not r.editable, r.relative.casefold()))

    def definitions(self) -> dict[str, Block]:
        definitions = {}
        for ref in sorted(self.files(True), key=lambda r: r.relative.casefold()):
            try:
                root = parse_file(ref.path)
            except Exception:
                continue
            definitions.update(self._named_blocks(root))
        return definitions

    def _named_blocks(self, root: Block):
        if self.kind in ("autonomy", "technology_sharing"):
            wrapper = "autonomy_state" if self.kind == "autonomy" else "technology_sharing_group"
            for block in root.get_all_ci(wrapper):
                if isinstance(block, Block):
                    yield block.get_scalar_ci("id", ""), block
        elif self.kind == "bookmarks":
            container = root.get_block_ci("bookmarks") or Block()
            for block in container.get_all_ci("bookmark"):
                if isinstance(block, Block):
                    yield block.get_scalar_ci("name", ""), block
        else:
            for pair in root.pairs():
                if isinstance(pair.value, Block):
                    yield pair.key, pair.value

    def ids(self) -> list[str]:
        return sorted(key for key in self.definitions() if key)

    def inspect(self, text: str) -> dict[str, Block]:
        return dict(self._named_blocks(parse(text, recover=False)))

    def validate(self, text: str) -> list[str]:
        """Syntax is strict; schema warnings don't block valid custom scripts."""
        root = parse(text, recover=False)
        warnings = []
        seen = set()
        blocks = list(self._named_blocks(root))
        if text.strip() and not blocks:
            warnings.append("No recognized definition blocks.")
        for key, block in blocks:
            label = key or "(unnamed)"
            if not key or key.casefold() in seen:
                warnings.append(f"{label}: missing or duplicate identifier.")
            seen.add(key.casefold())
            if self.kind == "autonomy":
                for field, maximum in (("min_freedom_level", 0.99),
                                       ("manpower_influence", 1),
                                       ("peace_conference_initial_freedom", 1)):
                    value = block.get_ci(field)
                    if value is None and field != "min_freedom_level":
                        continue
                    if not _valid_number(value, 0, maximum):
                        warnings.append(f"{label}: {field} should be between 0 and {maximum}.")
            elif self.kind == "balance_of_power":
                warnings.extend(_check_balance(label, block))
            elif self.kind == "technology_sharing":
                for field in ("name", "desc"):
                    if not block.get_scalar_ci(field):
                        warnings.append(f"{label}: set the {field} localisation key.")
                bonus = block.get_ci("research_sharing_per_country_bonus")
                if bonus is not None and not _valid_number(bonus, 0, 1):
                    warnings.append(f"{label}: sharing bonus should be between 0 and 1.")
            elif self.kind == "game_rules":
                options = [b for field in ("default", "option") for b in block.get_all_ci(field)
                           if isinstance(b, Block)]
                names = [b.get_scalar_ci("name", "") for b in options]
                if not options or "" in names or len(set(names)) != len(names):
                    warnings.append(f"{label}: add uniquely named options.")
                if len(block.get_all_ci("default")) > 1:
                    warnings.append(f"{label}: more than one default option.")
            elif self.kind == "bookmarks" and not block.get_scalar_ci("date"):
                warnings.append(f"{label}: set a start date.")
        return warnings

    def save(self, ref: DefinitionFile, text: str) -> None:
        if not ref.editable:
            raise ValueError("Copy this file into the mod before editing it.")
        self.validate(text)
        path = safe_path(self.context.mod.path.resolve(), ref.relative)
        atomic_write(path, data=text.encode("utf-8"))

    def definition_entries(self, text: str) -> list[DefinitionEntry]:
        """Locate individual definitions without reformatting other entries."""
        root = source_tree(text)
        key, field = {
            "autonomy": ("autonomy_state", "id"),
            "technology_sharing": ("technology_sharing_group", "id"),
            "bookmarks": ("bookmark", "name"),
        }.get(self.kind, (None, None))
        containers = [root]
        if self.kind == "bookmarks":
            containers = [pair.children[-1] for pair in pairs(root, "bookmarks") if _block_pair(pair)]
        entries = []
        for container in containers:
            for pair in pairs(container, key):
                if not _block_pair(pair):
                    continue
                name = pair_key(pair)
                if field is not None:
                    name = next((str(p.children[-1]).strip('"') for p in pairs(pair.children[-1], field)
                                 if not isinstance(p.children[-1], Tree)), "")
                entries.append(DefinitionEntry(name or "(unnamed)", pair.meta.start_pos, pair.meta.end_pos))
        return entries

    def remove_definition(self, ref: DefinitionFile, text: str, entry: DefinitionEntry) -> None:
        path = self._editable_path(ref)
        if path.read_bytes() != text.encode("utf-8"):
            raise ValueError("This file changed on disk. Refresh the list before deleting the definition.")
        if entry not in self.definition_entries(text):
            raise ValueError("This definition is no longer in the file.")
        start, end = entry.start, entry.end
        line_start = text.rfind("\n", 0, start) + 1
        line_end = text.find("\n", end)
        if line_end != -1 and not text[line_start:start].strip() and not text[end:line_end].strip():
            start, end = line_start, line_end + 1
        self.save(ref, text[:start] + text[end:])

    def delete_file(self, ref: DefinitionFile) -> None:
        self._editable_path(ref).unlink()

    def _editable_path(self, ref: DefinitionFile) -> Path:
        if not ref.editable or Path(ref.relative).parent.as_posix() != self.folder:
            raise ValueError("Only files in the current mod can be deleted.")
        return safe_path(self.context.mod.path.resolve(), ref.relative)

    def copy(self, ref: DefinitionFile) -> DefinitionFile:
        path = safe_path(self.context.mod.path.resolve(), ref.relative)
        if path.exists():
            raise FileExistsError(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        atomic_write(path, source=ref.path)
        return DefinitionFile(path, ref.relative, "Mod", True)

    def create(self, key: str) -> DefinitionFile:
        if not _ID.fullmatch(key) or len(key) > 75:
            raise ValueError("Use 1–75 letters, digits, or underscores for the ID.")
        if key.casefold() in {existing.casefold() for existing in self.ids()}:
            raise ValueError(f"Definition already exists: {key}")
        rel = self.context.generated_rel(f"{self.folder}/{key}.txt", unique=True)
        path = safe_path(self.context.mod.path.resolve(), rel)
        if path.exists():
            raise FileExistsError(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        ref = DefinitionFile(path, rel, "Mod", True)
        self.save(ref, template(self.kind, key))
        return ref


def _block_pair(pair):
    value = pair.children[-1]
    return pair.children[1] == "=" and isinstance(value, Tree) and value.data == "block"


def _valid_number(value, minimum, maximum):
    number = value.as_float() if isinstance(value, Scalar) else None
    return number is not None and minimum <= number <= maximum


def _check_balance(key, block):
    sides = [b for b in block.get_all_ci("side") if isinstance(b, Block)]
    ids = [b.get_scalar_ci("id", "") for b in sides]
    if len(ids) < 2 or "" in ids or len(ids) != len(set(ids)):
        yield f"{key}: add at least two uniquely named sides."
    left, right = block.get_scalar_ci("left_side"), block.get_scalar_ci("right_side")
    if left not in ids or right not in ids or left == right:
        yield f"{key}: choose two different default side IDs."
    value = block.get_ci("initial_value")
    if value is not None and not _valid_number(value, -1, 1):
        yield f"{key}: initial_value must be between -1 and 1."
    range_ids = set()
    for parent in [block, *sides]:
        for r in parent.get_all_ci("range"):
            if not isinstance(r, Block):
                continue
            name = r.get_scalar_ci("id", "")
            lo, hi = r.get_ci("min"), r.get_ci("max")
            if not name or name in range_ids:
                yield f"{key}: missing or duplicate range ID {name!r}."
            range_ids.add(name)
            if (not _valid_number(lo, -1, 1) or not _valid_number(hi, -1, 1)
                    or lo.as_float() >= hi.as_float()):
                yield f"{key}/{name}: use -1 ≤ min < max ≤ 1."


def template(kind: str, key: str) -> str:
    if kind == "autonomy":
        return (
            f"autonomy_state = {{\n\tid = {key}\n\tis_puppet = yes\n"
            "\tmin_freedom_level = 0.35\n\tpeace_conference_initial_freedom = 0.5\n"
            "\tmanpower_influence = 0.5\n\tuse_overlord_color = no\n"
            "\trule = {}\n\tmodifier = {}\n\tallowed = {}\n"
            "\tai_subject_wants_higher = { factor = 1 }\n"
            "\tai_overlord_wants_lower = { factor = 1 }\n"
            "\tcan_take_level = {}\n\tcan_lose_level = {}\n}\n")
    if kind == "balance_of_power":
        return (
            f"{key} = {{\n\tinitial_value = 0\n\tleft_side = {key}_left\n"
            f"\tright_side = {key}_right\n"
            f"\trange = {{ id = {key}_center min = -0.1 max = 0.1 }}\n"
            f"\tside = {{\n\t\tid = {key}_left\n"
            f"\t\trange = {{ id = {key}_left_range min = -1 max = -0.1 }}\n\t}}\n"
            f"\tside = {{\n\t\tid = {key}_right\n"
            f"\t\trange = {{ id = {key}_right_range min = 0.1 max = 1 }}\n\t}}\n}}\n")
    if kind == "bookmarks":
        return (
            "bookmarks = {\n\tbookmark = {\n"
            f"\t\tname = {key}\n\t\tdesc = {key}_desc\n"
            "\t\tdate = 1936.1.1.12\n\t\tpicture = GFX_select_date_1936\n"
            "\t\tdefault_country = GER\n\t\tGER = { ideology = fascism }\n\t}\n}\n")
    if kind == "game_rules":
        return (f"{key} = {{\n\tname = {key}_name\n\tdesc = {key}_desc\n"
                f"\tdefault = {{ name = DEFAULT text = {key}_default }}\n"
                f"\toption = {{ name = ALTERNATE text = {key}_alternate }}\n}}\n")
    if kind == "technology_sharing":
        return (f"technology_sharing_group = {{\n\tid = {key}\n\tname = {key}_name\n"
                f"\tdesc = {key}_desc\n\tpicture = GFX_technology_sharing_default\n"
                "\tresearch_sharing_per_country_bonus = 0.05\n\tis_faction_sharing = no\n"
                "\tavailable = {}\n\t# categories = { infantry industry }\n}\n")
    return f"{key} = {{\n\tpower_balance_weekly = 0.01\n}}\n"
