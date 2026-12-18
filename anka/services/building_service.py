"""Building definitions (``common/buildings``) — catalogue and full editor model.

Building files are shaped as ``buildings = { <id> = { ... } }``. The scope
discriminator is the ``level_cap`` block: ``province_max`` makes a building
*provincial* (placed per province inside a state's ``buildings`` block, e.g.
``3838 = { naval_base = 3 }``), otherwise it is a *state* building
(``infrastructure = 2``). ``only_costal`` (game spelling!) restricts a building
to coastal provinces.

The light ``buildings()`` / ``state_buildings()`` / ``province_buildings()`` /
``get()`` catalogue is used by the map editor and validation. The layered
document model (``BuildingDocRef`` / ``BuildingDocument`` / ``BuildingEntry``)
backed by ``list_docs`` gives the standalone buildings editor read/write
support with mod-side override tracking, leaving base-game and dependency files
read-only.
"""
from __future__ import annotations

import copy
import re
from dataclasses import dataclass, field
from math import isfinite
from pathlib import Path

from ..config.constants import GAME_DIRS
from ..core.localisation import LocFile
from ..core.pdx import Block, Pair, Scalar, dump_file, dumps, parse, parse_file
from ..domain.mod import ModContext
from ._fsutil import ensure_filename_case
from ._layerdocs import layered_docs
from .workspace_paths import atomic_write, safe_path

BUILDINGS_DIR = GAME_DIRS.BUILDINGS
CONTAINER_KEY = "buildings"
_ID = re.compile(r"[a-z][a-z0-9_]*")
_MOD_KEY = re.compile(r"[A-Za-z_][A-Za-z0-9_.]*")
_KEY_RE = re.compile(r"^\s*([A-Za-z_][\w.]*)\s*=\s*\{")
_FILE_RE = re.compile(r"^[\w.-]+$")

# Keys surfaced by the inspector (everything else survives round-trips as
# "other attributes").
_HANDLED_KEYS = frozenset({
    "base_cost", "value", "icon_frame", "level_cap", "max_level",
    "only_costal", "state_modifiers", "country_modifiers", "show_modifier",
})

MODIFIER_GROUPS = ("state_modifiers", "country_modifiers")


@dataclass(frozen=True)
class BuildingDef:
    name: str
    scope: str                  # "state" | "shared" | "province"
    max_level: int
    only_coastal: bool
    shares_slots: bool
    icon_frame: int
    base_cost: int = 0
    value: int = 0


@dataclass
class Issue:
    severity: str            # "error" | "warning"
    code: str                # locale key suffix: buildings.issue.<code>
    subject: str
    detail: str = ""
    rel_file: str = ""


@dataclass
class BuildingDocRef:
    rel_file: str
    source_root: Path
    is_vanilla: bool
    edited: bool = False
    names: list[str] = field(default_factory=list)

    @property
    def path(self) -> Path:
        return self.source_root / self.rel_file


def parse_modifier_script(script: str, field_name: str = "modifiers") -> list[Pair]:
    """Validate modifier text as ``modifier_id = number`` lines.

    Comments and blank lines are accepted by the PDX parser; every remaining
    item must be a bare numeric scalar assigned to an identifier-like key.
    """
    block = parse(script or "", recover=False)
    pairs: list[Pair] = []
    for item in block.items:
        if (not isinstance(item, Pair) or item.op != "="
                or not isinstance(item.value, Scalar) or item.value.quoted
                or not _MOD_KEY.fullmatch(item.key)
                or not isfinite(item.value.as_float(float("nan")))):
            raise ValueError(f"Use modifier_id = number in {field_name}.")
        pairs.append(Pair(item.key, Scalar(item.value.raw)))
    return pairs


class BuildingEntry:
    """Block-backed view over one ``<id> = { ... }`` building definition."""

    def __init__(self, pair: Pair):
        self.pair = pair

    @property
    def name(self) -> str:
        return self.pair.key

    @property
    def block(self) -> Block:
        return self.pair.value

    def definition(self) -> BuildingDef:
        return BuildingDef(
            name=self.name,
            scope=self.scope,
            max_level=self.max_level,
            only_coastal=self.only_coastal,
            shares_slots=self.shares_slots,
            icon_frame=self.icon_frame,
            base_cost=self.base_cost,
            value=self.value,
        )

    # ------------------------------------------------------------- core fields
    @property
    def _cap(self) -> Block | None:
        return self.block.get_block_ci("level_cap")

    @property
    def scope(self) -> str:
        cap = self._cap
        if cap is not None:
            if isinstance(cap.get_ci("province_max"), Scalar):
                return "province"
        if self.shares_slots:
            return "shared"
        return "state"

    @property
    def shares_slots(self) -> bool:
        cap = self._cap
        if cap is None:
            return False
        value = cap.get_ci("shares_slots")
        return isinstance(value, Scalar) and value.as_bool()

    def set_scope(self, scope: str) -> None:
        if scope not in ("state", "shared", "province"):
            raise ValueError("Choose a valid building scope.")
        level = max(1, self.max_level)
        cap = self._cap
        if cap is None:
            cap = Block()
            self.block.set_ci("level_cap", cap)
        if scope == "province":
            cap.remove_ci("state_max")
            cap.remove_ci("shares_slots")
            cap.set_ci("province_max", level)
        elif scope == "shared":
            cap.remove_ci("province_max")
            cap.set_ci("state_max", level)
            cap.set_ci("shares_slots", True)
        else:
            cap.remove_ci("province_max")
            cap.remove_ci("shares_slots")
            cap.set_ci("state_max", level)

    @property
    def max_level(self) -> int:
        max_level = 15
        cap = self._cap
        if cap is not None:
            pmax = cap.get_ci("province_max")
            smax = cap.get_ci("state_max")
            if isinstance(pmax, Scalar):
                max_level = _to_int(pmax, max_level)
            elif isinstance(smax, Scalar):
                max_level = _to_int(smax, max_level)
        legacy = self.block.get_ci("max_level")
        if isinstance(legacy, Scalar):
            max_level = _to_int(legacy, max_level)
        return max_level

    def set_max_level(self, value: int) -> None:
        value = int(value)
        if value < 1:
            raise ValueError("Maximum level must be a positive whole number.")
        cap = self._cap
        if cap is None:
            cap = Block()
            self.block.set_ci("level_cap", cap)
        if self.scope == "province":
            cap.remove_ci("state_max")
            cap.set_ci("province_max", value)
        else:
            cap.remove_ci("province_max")
            cap.set_ci("state_max", value)
        if self.block.has_ci("max_level"):
            self.block.set_ci("max_level", value)

    @property
    def only_coastal(self) -> bool:
        value = self.block.get_ci("only_costal")     # sic — game spelling
        return isinstance(value, Scalar) and value.as_bool()

    def set_only_coastal(self, value: bool) -> None:
        if value:
            self.block.set_ci("only_costal", True)
        else:
            self.block.remove_ci("only_costal")

    @property
    def icon_frame(self) -> int:
        value = self.block.get_ci("icon_frame")
        return _to_int(value, 0) if isinstance(value, Scalar) else 0

    def set_icon_frame(self, value: int) -> None:
        value = int(value)
        if value < 1:
            raise ValueError("Icon frame must be a positive whole number.")
        self.block.set_ci("icon_frame", value)

    @property
    def base_cost(self) -> int:
        value = self.block.get_ci("base_cost")
        return _to_int(value, 0) if isinstance(value, Scalar) else 0

    def set_base_cost(self, value: int) -> None:
        value = int(value)
        if value < 1:
            raise ValueError("Construction cost must be a positive whole number.")
        self.block.set_ci("base_cost", value)

    @property
    def value(self) -> int:
        value = self.block.get_ci("value")
        return _to_int(value, 0) if isinstance(value, Scalar) else 0

    def set_value(self, value: int) -> None:
        value = int(value)
        if value < 0:
            raise ValueError("Value must be a non-negative whole number.")
        self.block.set_ci("value", value)

    # --------------------------------------------------------------- modifiers
    def _modifier_block(self, group: str, create: bool = False) -> Block | None:
        if group not in MODIFIER_GROUPS:
            raise ValueError(f"Unknown modifier group: {group}")
        outer = self.block.get_block_ci(group)
        if outer is None:
            if not create:
                return None
            outer = Block()
            self.block.set_ci(group, outer)
        nested = outer.get_block_ci("modifiers")
        if nested is not None:
            return nested
        direct = [p for p in outer.pairs() if isinstance(p.value, Scalar)]
        if direct or group == "state_modifiers" or not create:
            return outer
        nested = Block()
        outer.set_ci("modifiers", nested)
        return nested

    def modifiers(self, group: str) -> list[Pair]:
        blk = self._modifier_block(group)
        if blk is None:
            return []
        return [p for p in blk.pairs() if isinstance(p.value, Scalar)]

    def add_modifier(self, group: str, key: str, value: str = "0.05") -> Pair:
        key = key.strip()
        if not _MOD_KEY.fullmatch(key):
            raise ValueError("Use a valid modifier id (letters, digits, underscores or dots).")
        raw = str(value).strip()
        try:
            number = float(raw)
        except ValueError as exc:
            raise ValueError("Modifier value must be a number.") from exc
        if not isfinite(number):
            raise ValueError("Modifier value must be a finite number.")
        blk = self._modifier_block(group, create=True)
        pair = Pair(key, Scalar(raw))
        blk.items.append(pair)
        self.block.set_ci("show_modifier", True)
        return pair

    def remove_modifier(self, group: str, pair: Pair, *, cleanup: bool = True) -> None:
        blk = self._modifier_block(group)
        if blk is None:
            return
        blk.items = [it for it in blk.items if it is not pair]
        if cleanup:
            self._cleanup_modifier_group(group)

    def set_modifier_value(self, pair: Pair, value: str) -> None:
        raw = str(value).strip()
        try:
            number = float(raw)
        except ValueError as exc:
            raise ValueError("Modifier value must be a number.") from exc
        if not isfinite(number):
            raise ValueError("Modifier value must be a finite number.")
        pair.value = Scalar(raw)

    def modifier_script(self, group: str) -> str:
        blk = self._modifier_block(group)
        pairs = self.modifiers(group)
        if blk is None or not pairs:
            return ""
        return dumps(Block([Pair(p.key, p.value) for p in pairs]), top_level=False)

    def set_modifier_script(self, group: str, script: str,
                            field_name: str | None = None) -> None:
        pairs = parse_modifier_script(script, field_name or group)
        for pair in list(self.modifiers(group)):
            self.remove_modifier(group, pair, cleanup=False)
        blk = self._modifier_block(group)
        if blk is not None:
            blk.items = [it for it in blk.items
                         if not (isinstance(it, Pair) and isinstance(it.value, Scalar))]
        if not pairs:
            self._cleanup_modifier_group(group)
            if not self.modifiers("state_modifiers") and not self.modifiers("country_modifiers"):
                self.block.remove_ci("show_modifier")
            return
        blk = self._modifier_block(group, create=True)
        blk.items.extend(pairs)
        self.block.set_ci("show_modifier", True)

    def _cleanup_modifier_group(self, group: str) -> None:
        outer = self.block.get_block_ci(group)
        if outer is not None:
            nested = outer.get_block_ci("modifiers")
            if nested is not None and not nested.items:
                outer.remove_ci("modifiers")
            if not outer.items:
                self.block.remove_ci(group)
        if not self.modifiers("state_modifiers") and not self.modifiers("country_modifiers"):
            self.block.remove_ci("show_modifier")

    def other_keys(self) -> list[str]:
        out: list[str] = []
        for pair in self.block.pairs():
            if pair.key.lower() not in _HANDLED_KEYS and pair.key not in out:
                out.append(pair.key)
        return out


class BuildingDocument:
    def __init__(self, ref: BuildingDocRef, root: Block):
        self.ref = ref
        self.root = root

    def container(self, create: bool = False) -> Block | None:
        block = self.root.get_block_ci(CONTAINER_KEY)
        if block is None and create:
            block = Block()
            self.root.set_ci(CONTAINER_KEY, block)
        return block

    def entries(self) -> list[BuildingEntry]:
        block = self.container()
        if block is None:
            return []
        return [BuildingEntry(p) for p in block.pairs()
                if isinstance(p.value, Block)]

    def find(self, name: str) -> BuildingEntry | None:
        low = name.casefold()
        return next((e for e in self.entries() if e.name.casefold() == low), None)


class BuildingService:
    def __init__(self, context: ModContext):
        self.ctx = context
        self._defs: dict[str, BuildingDef] | None = None
        self._doc_cache: dict[str, tuple[float, BuildingDocument]] = {}

    # --------------------------------------------------------------- catalogue
    def buildings(self, refresh: bool = False) -> dict[str, BuildingDef]:
        if self._defs is None or refresh:
            self._defs = self._load()
        return self._defs

    def state_buildings(self) -> list[BuildingDef]:
        return [b for b in self.buildings().values() if b.scope in ("state", "shared")]

    def province_buildings(self) -> list[BuildingDef]:
        return [b for b in self.buildings().values() if b.scope == "province"]

    def get(self, name: str) -> BuildingDef | None:
        return self.buildings().get(name)

    # ---------------------------------------------------------- layered documents
    def list_docs(self, include_vanilla: bool = True) -> list[BuildingDocRef]:
        return layered_docs(
            self.ctx, BUILDINGS_DIR, self._scan_dir,
            include_vanilla=include_vanilla,
            set_edited=lambda r: setattr(r, "edited", True))

    def _scan_dir(self, root: Path, is_vanilla: bool) -> list[BuildingDocRef]:
        folder = root / BUILDINGS_DIR
        if not folder.is_dir():
            return []
        return [BuildingDocRef(rel_file=f"{BUILDINGS_DIR}/{file.name}",
                               source_root=root, is_vanilla=is_vanilla,
                               names=self._quick_scan(file))
                for file in sorted(folder.glob("*.txt")) if file.is_file()]

    @staticmethod
    def _quick_scan(file: Path) -> list[str]:
        """Names of buildings inside the top-level ``buildings`` block."""
        try:
            text = file.read_text(encoding="utf-8-sig", errors="replace")
        except OSError:
            return []
        names: list[str] = []
        depth = 0
        for line in text.splitlines():
            code = line.split("#", 1)[0]
            if depth == 1:
                match = _KEY_RE.match(code)
                if match:
                    names.append(match.group(1))
            depth += code.count("{") - code.count("}")
            if depth < 0:
                depth = 0
        if not names and text.strip():
            # Compact one-line files defeat the line scanner — parse to recover.
            try:
                block = parse_file(file).get_block_ci(CONTAINER_KEY)
            except Exception:
                block = None
            if block is not None:
                names = [p.key for p in block.pairs() if isinstance(p.value, Block)]
        return names

    def load(self, ref: BuildingDocRef) -> BuildingDocument:
        key = str(ref.path).lower()
        try:
            mtime = ref.path.stat().st_mtime
        except OSError:
            mtime = 0.0
        cached = self._doc_cache.get(key)
        if cached is not None and cached[0] == mtime:
            doc = cached[1]
            doc.ref = ref
            return doc
        doc = BuildingDocument(ref, parse_file(ref.path))
        self._doc_cache[key] = (mtime, doc)
        return doc

    def save(self, doc: BuildingDocument) -> None:
        if doc.ref.is_vanilla:
            raise PermissionError("Refusing to write a vanilla or dependency file")
        target = ensure_filename_case(doc.ref.path)
        target.parent.mkdir(parents=True, exist_ok=True)
        dump_file(doc.root, target)
        try:
            self._doc_cache[str(doc.ref.path).lower()] = (target.stat().st_mtime, doc)
        except OSError:
            pass
        doc.ref.names = [e.name for e in doc.entries()]
        self._defs = None

    def copy_to_mod(self, ref: BuildingDocRef) -> BuildingDocRef:
        if not ref.is_vanilla:
            return ref
        target = self.ctx.mod.path / ref.rel_file
        target.parent.mkdir(parents=True, exist_ok=True)
        target = ensure_filename_case(target)
        if not target.exists():
            target.write_bytes(ref.path.read_bytes())
        return BuildingDocRef(rel_file=ref.rel_file,
                              source_root=self.ctx.mod.path, is_vanilla=False,
                              edited=True, names=list(ref.names))

    def delete_file(self, ref: BuildingDocRef) -> None:
        if ref.is_vanilla:
            raise PermissionError("Refusing to delete a vanilla file")
        if ref.path.exists():
            ref.path.unlink()
        self._doc_cache.pop(str(ref.path).lower(), None)
        self._defs = None

    # -------------------------------------------------------------------- CRUD
    def create_doc(self, filename: str) -> BuildingDocument:
        filename = filename.strip()
        if filename and not filename.endswith(".txt"):
            filename += ".txt"
        if (not filename or Path(filename).name != filename
                or not _FILE_RE.fullmatch(filename) or filename.startswith(".")):
            raise ValueError("Enter a plain .txt filename (letters, digits, _, - or .).")
        rel = f"{BUILDINGS_DIR}/{filename}"
        for root in self.ctx.override_roots(BUILDINGS_DIR):
            folder = root / BUILDINGS_DIR
            if folder.is_dir() and any(
                    p.name.casefold() == filename.casefold()
                    for p in folder.glob("*.txt")):
                raise ValueError(f"A file named {filename} already exists.")
        ref = BuildingDocRef(rel_file=rel, source_root=self.ctx.mod.path,
                             is_vanilla=False)
        doc = BuildingDocument(ref, Block([Pair(CONTAINER_KEY, Block())]))
        self._doc_cache[str(ref.path).lower()] = (0.0, doc)
        return doc

    def mod_target_doc(self) -> BuildingDocument:
        for ref in self.list_docs(include_vanilla=False):
            if ref.is_vanilla:
                continue
            try:
                return self.load(ref)
            except Exception:
                continue
        rel = self.ctx.generated_rel(f"{BUILDINGS_DIR}/buildings.txt", unique=True)
        ref = BuildingDocRef(rel_file=rel, source_root=self.ctx.mod.path,
                             is_vanilla=False)
        doc = BuildingDocument(ref, Block([Pair(CONTAINER_KEY, Block())]))
        self._doc_cache[str(ref.path).lower()] = (0.0, doc)
        return doc

    def add_entry(self, doc: BuildingDocument, name: str, *,
                  scope: str = "state", max_level: int = 10,
                  base_cost: int = 6000, value: int = 1,
                  icon_frame: int = 1, coastal: bool = False,
                  state_modifiers: str = "",
                  country_modifiers: str = "") -> BuildingEntry:
        name = name.strip()
        self._check_new_name(doc, name)
        if scope not in ("state", "shared", "province"):
            raise ValueError("Choose a valid building scope.")
        for label, number in (("Construction cost", base_cost),
                              ("Maximum level", max_level),
                              ("Icon frame", icon_frame)):
            if not isinstance(number, int) or isinstance(number, bool) or number < 1:
                raise ValueError(f"{label} must be a positive whole number.")
        if not isinstance(value, int) or isinstance(value, bool) or value < 0:
            raise ValueError("Value must be a non-negative whole number.")
        state_pairs = parse_modifier_script(state_modifiers, "state_modifiers")
        country_pairs = parse_modifier_script(country_modifiers, "country_modifiers")

        entry = BuildingEntry(Pair(name, Block()))
        doc.container(create=True).items.append(entry.pair)
        try:
            entry.set_scope(scope)
            entry.set_max_level(max_level)
            entry.set_base_cost(base_cost)
            entry.set_value(value)
            entry.set_icon_frame(icon_frame)
            entry.set_only_coastal(bool(coastal))
            if state_pairs:
                entry.set_modifier_script("state_modifiers",
                                          "".join(f"{p.key} = {p.value.raw}\n"
                                                  for p in state_pairs))
            if country_pairs:
                entry.set_modifier_script("country_modifiers",
                                          "".join(f"{p.key} = {p.value.raw}\n"
                                                  for p in country_pairs))
        except Exception:
            self.remove_entry(doc, entry)
            raise
        self._defs = None
        return entry

    def remove_entry(self, doc: BuildingDocument, entry: BuildingEntry) -> None:
        block = doc.container()
        if block is not None:
            block.items = [it for it in block.items if it is not entry.pair]
        self._defs = None

    def rename_entry(self, doc: BuildingDocument, entry: BuildingEntry,
                     new_name: str) -> None:
        new_name = new_name.strip()
        self._check_new_name(doc, new_name, allow=entry.name)
        entry.pair.key = new_name
        self._defs = None

    def duplicate_entry(self, doc: BuildingDocument, entry: BuildingEntry,
                        new_name: str) -> BuildingEntry:
        new_name = new_name.strip()
        self._check_new_name(doc, new_name)
        clone = copy.deepcopy(entry.block)
        pair = Pair(new_name, clone)
        doc.container(create=True).items.append(pair)
        self._defs = None
        return BuildingEntry(pair)

    def _check_new_name(self, doc: BuildingDocument, name: str,
                        *, allow: str | None = None) -> None:
        if not _ID.fullmatch(name):
            raise ValueError("Use a lowercase building ID starting with a letter "
                             "(letters, digits, and underscores).")
        allowed = allow.casefold() if allow else None
        taken = {e.name.casefold() for e in doc.entries()
                 if e.name.casefold() != allowed}
        taken |= {key.casefold() for key in self.buildings(refresh=True)
                  if key.casefold() != allowed}
        if name.casefold() in taken:
            raise ValueError(f"A building named {name} already exists.")

    # -------------------------------------------------------------- validation
    def validate(self, docs: list[BuildingDocument],
                 known_modifiers: dict | set | None = None,
                 loc_has=None, language: str = "") -> list[Issue]:
        issues: list[Issue] = []
        seen: dict[str, str] = {}
        for doc in docs:
            rel = doc.ref.rel_file
            for entry in doc.entries():
                name = entry.name
                folded = name.casefold()
                if not _ID.fullmatch(name):
                    issues.append(Issue("error", "bad_id", name, rel_file=rel))
                if folded in seen:
                    issues.append(Issue("error", "duplicate_id", name,
                                        detail=seen[folded], rel_file=rel))
                else:
                    seen[folded] = rel

                body = entry.block
                cost = body.get_ci("base_cost")
                if not isinstance(cost, Scalar) or cost.quoted:
                    detail = "missing" if cost is None else "block"
                    issues.append(Issue("error", "bad_cost", name,
                                        detail=detail, rel_file=rel))
                else:
                    parsed = cost.as_int(None)
                    if parsed is None or parsed < 1:
                        issues.append(Issue("error", "bad_cost", name,
                                            detail=cost.raw, rel_file=rel))

                val = body.get_ci("value")
                if val is not None:
                    parsed = (val.as_int(None) if isinstance(val, Scalar)
                              and not val.quoted else None)
                    if parsed is None or parsed < 0:
                        detail = val.raw if isinstance(val, Scalar) else "block"
                        issues.append(Issue("error", "bad_value", name,
                                            detail=detail, rel_file=rel))

                cap = body.get_block_ci("level_cap")
                legacy = body.get_ci("max_level")
                if cap is None and not isinstance(legacy, Scalar):
                    issues.append(Issue("warning", "missing_level_cap", name,
                                        rel_file=rel))
                if cap is not None:
                    has_cap = False
                    for key in ("province_max", "state_max"):
                        raw = cap.get_ci(key)
                        if isinstance(raw, Scalar):
                            has_cap = True
                            parsed = raw.as_int(None)
                            if parsed is None or parsed < 1:
                                issues.append(Issue(
                                    "error", "bad_level", name,
                                    detail=f"level_cap.{key} = {raw.raw}",
                                    rel_file=rel))
                    if not has_cap:
                        issues.append(Issue("warning", "missing_level_cap", name,
                                            rel_file=rel))
                if isinstance(legacy, Scalar):
                    parsed = legacy.as_int(None)
                    if parsed is None or parsed < 1:
                        issues.append(Issue("error", "bad_level", name,
                                            detail=f"max_level = {legacy.raw}",
                                            rel_file=rel))

                icon = body.get_ci("icon_frame")
                if not isinstance(icon, Scalar):
                    issues.append(Issue("warning", "bad_icon_frame", name,
                                        detail="missing", rel_file=rel))
                else:
                    parsed = icon.as_int(None)
                    if parsed is None or parsed < 1:
                        issues.append(Issue("warning", "bad_icon_frame", name,
                                            detail=icon.raw, rel_file=rel))

                # only_costal is valid for every scope (e.g. naval bases and dockyards).
                for group in MODIFIER_GROUPS:
                    blk = entry._modifier_block(group)
                    if blk is None:
                        continue
                    for pair in blk.pairs():
                        value = pair.value
                        raw = value.raw if isinstance(value, Scalar) else ""
                        number = (value.as_float(float("nan"))
                                  if isinstance(value, Scalar) and not value.quoted
                                  else float("nan"))
                        if not isfinite(number):
                            issues.append(Issue(
                                "error", "bad_modifier", name,
                                detail=f"{group}.{pair.key} = {raw}".strip(),
                                rel_file=rel))
                        elif known_modifiers is not None \
                                and pair.key not in known_modifiers:
                            issues.append(Issue("warning", "unknown_modifier", name,
                                                detail=pair.key, rel_file=rel))

                if loc_has is not None and not loc_has(name):
                    issues.append(Issue("warning", "missing_loc", name,
                                        detail=language or "english",
                                        rel_file=rel))
        return issues

    # ------------------------------------------------------------------ creator
    def create(self, building_id, *, name, description="", scope="state",
               cost=6000, max_level=5, icon_frame=1, coastal=False,
               state_modifiers="", country_modifiers="",
               value=1) -> BuildingDef:
        building_id, name = str(building_id).strip(), str(name).strip()
        if not _ID.fullmatch(building_id):
            raise ValueError("Use a lowercase building ID starting with a letter "
                             "(letters, digits, and underscores).")
        if not name:
            raise ValueError("Enter a display name.")
        if scope not in ("state", "shared", "province"):
            raise ValueError("Choose a valid building scope.")
        for label, number in (("Construction cost", cost),
                              ("Maximum level", max_level),
                              ("Icon frame", icon_frame)):
            if not isinstance(number, int) or isinstance(number, bool) or number < 1:
                raise ValueError(f"{label} must be a positive whole number.")
        if not isinstance(value, int) or isinstance(value, bool) or value < 0:
            raise ValueError("Value must be a non-negative whole number.")
        if building_id.casefold() in {key.casefold()
                                      for key in self.buildings(refresh=True)}:
            raise ValueError(f"A building named {building_id} already exists.")

        state_pairs = parse_modifier_script(state_modifiers, "state_modifiers")
        country_pairs = parse_modifier_script(country_modifiers, "country_modifiers")

        cap = Block().set("province_max" if scope == "province" else "state_max",
                          max_level)
        if scope == "shared":
            cap.set("shares_slots", True)
        body = (Block().set("base_cost", cost).set("value", value)
                .set("icon_frame", icon_frame).set("level_cap", cap))
        if coastal:
            body.set("only_costal", True)
        if state_pairs:
            body.set("state_modifiers", Block(state_pairs))
        if country_pairs:
            body.set("country_modifiers", Block().set("modifiers", Block(country_pairs)))
        if state_pairs or country_pairs:
            body.set("show_modifier", True)

        root = self.ctx.mod.path.resolve()
        definition = safe_path(root, self.ctx.generated_rel(
            f"{BUILDINGS_DIR}/{building_id}.txt", unique=True))
        loc_path = safe_path(root, self.ctx.generated_rel(
            f"localisation/english/building_{building_id}_l_english.yml",
            unique=True))
        loc = (LocFile("english").set(building_id, name)
               .set(f"{building_id}_plural", name)
               .set(f"{building_id}_desc", description.strip()))
        script = dumps(Block().set("buildings", Block().set(building_id, body)))
        for path in (definition, loc_path):
            path.parent.mkdir(parents=True, exist_ok=True)
        atomic_write(loc_path, data=loc.dumps().encode("utf-8-sig"))
        try:
            atomic_write(definition, data=script.encode("utf-8"))
        except OSError:
            loc_path.unlink(missing_ok=True)
            raise
        result = self._parse_building(building_id, body)
        self._doc_cache.pop(str(definition).lower(), None)
        self._defs = None
        self._defs = self.buildings()
        self._defs[building_id] = result
        return result

    # -------------------------------------------------------------------- load
    def _load(self) -> dict[str, BuildingDef]:
        defs: dict[str, BuildingDef] = {}
        refs = self.list_docs(include_vanilla=True)     # highest priority first
        for ref in reversed(refs):                      # low → high overrides
            try:
                doc = self.load(ref)
            except Exception:
                continue
            for entry in doc.entries():
                defs[entry.name] = entry.definition()
        return defs

    @staticmethod
    def _parse_building(name: str, body: Block) -> BuildingDef:
        scope = "state"
        max_level = 15
        shares = False
        cap = body.get_block_ci("level_cap")
        if cap is not None:
            pmax = cap.get_ci("province_max")
            smax = cap.get_ci("state_max")
            if isinstance(pmax, Scalar):
                scope = "province"
                max_level = _to_int(pmax, max_level)
            elif isinstance(smax, Scalar):
                max_level = _to_int(smax, max_level)
            sh = cap.get_ci("shares_slots")
            if isinstance(sh, Scalar):
                shares = sh.as_bool()
        ml = body.get_ci("max_level")
        if isinstance(ml, Scalar):
            max_level = _to_int(ml, max_level)
        coastal = False
        oc = body.get_ci("only_costal")     # sic — the game key is misspelled
        if isinstance(oc, Scalar):
            coastal = oc.as_bool()
        frame = 0
        fr = body.get_ci("icon_frame")
        if isinstance(fr, Scalar):
            frame = _to_int(fr, 0)
        cost_raw = body.get_ci("base_cost")
        cost = _to_int(cost_raw, 0) if isinstance(cost_raw, Scalar) else 0
        val_raw = body.get_ci("value")
        val = _to_int(val_raw, 0) if isinstance(val_raw, Scalar) else 0
        if scope == "state" and shares:
            scope = "shared"
        return BuildingDef(name=name, scope=scope, max_level=max_level,
                           only_coastal=coastal, shares_slots=shares,
                           icon_frame=frame, base_cost=cost, value=val)


def _to_int(scalar: Scalar, default: int) -> int:
    value = scalar.as_int(default)
    return default if value is None else value
