"""Building definitions (``common/buildings``) for the map editor's state inspector.

The scope discriminator is the ``level_cap`` block: ``province_max`` makes a
building *provincial* (placed per province inside a state's ``buildings`` block,
e.g. ``3838 = { naval_base = 3 }``), otherwise it is a *state* building
(``infrastructure = 2``). ``only_costal`` (game spelling!) restricts a building
to coastal provinces. Never hardcode the list — mods add buildings.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from math import isfinite

from ..core.localisation import LocFile
from ..core.pdx import Block, Pair, Scalar, dumps, parse, parse_file
from ..domain.mod import ModContext
from .workspace_paths import atomic_write, safe_path

BUILDINGS_DIR = "common/buildings"
_ID = re.compile(r"[a-z][a-z0-9_]*")


@dataclass(frozen=True)
class BuildingDef:
    name: str
    scope: str                  # "state" | "province"
    max_level: int
    only_coastal: bool
    shares_slots: bool
    icon_frame: int


class BuildingService:
    def __init__(self, context: ModContext):
        self.ctx = context
        self._defs: dict[str, BuildingDef] | None = None

    def buildings(self, refresh: bool = False) -> dict[str, BuildingDef]:
        if self._defs is None or refresh:
            self._defs = self._load()
        return self._defs

    def state_buildings(self) -> list[BuildingDef]:
        return [b for b in self.buildings().values() if b.scope == "state"]

    def province_buildings(self) -> list[BuildingDef]:
        return [b for b in self.buildings().values() if b.scope == "province"]

    def get(self, name: str) -> BuildingDef | None:
        return self.buildings().get(name)

    def create(self, building_id, *, name, description="", scope="state", cost=6000, max_level=5,
               icon_frame=1, coastal=False, state_modifiers="", country_modifiers="") -> BuildingDef:
        building_id, name = building_id.strip(), name.strip()
        if not _ID.fullmatch(building_id):
            raise ValueError("Use a lowercase building ID starting with a letter (letters, digits, and underscores).")
        if not name:
            raise ValueError("Enter a display name.")
        if scope not in ("state", "shared", "province"):
            raise ValueError("Choose a valid building scope.")
        if min(cost, max_level, icon_frame) < 1:
            raise ValueError("Cost, maximum level, and icon frame must be positive whole numbers.")
        if building_id.casefold() in {key.casefold() for key in self.buildings(refresh=True)}:
            raise ValueError(f"A building named {building_id} already exists.")

        cap = Block().set("province_max" if scope == "province" else "state_max", max_level)
        if scope == "shared":
            cap.set("shares_slots", True)
        body = (Block().set("base_cost", cost).set("value", 1)
                .set("icon_frame", icon_frame).set("level_cap", cap))
        if coastal:
            body.set("only_costal", True)
        for field, script in (("state_modifiers", state_modifiers), ("country_modifiers", country_modifiers)):
            block = parse(script, recover=False)
            for item in block.items:
                if (not isinstance(item, Pair) or item.op != "=" or not isinstance(item.value, Scalar)
                        or item.value.quoted or not isfinite(item.value.as_float(float("nan")))):
                    raise ValueError(f"Use modifier_id = number in {field}.")
            if block.items:
                body.set(field, Block().set("modifiers", block) if field == "country_modifiers" else block)
                body.set("show_modifier", True)

        root = self.ctx.mod.path.resolve()
        definition = safe_path(root, self.ctx.generated_rel(f"{BUILDINGS_DIR}/{building_id}.txt", unique=True))
        loc_path = safe_path(root, self.ctx.generated_rel(
            f"localisation/english/building_{building_id}_l_english.yml", unique=True))
        loc = LocFile("english").set(building_id, name).set(f"{building_id}_desc", description.strip())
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
        self.buildings()[building_id] = result
        return result

    # ------------------------------------------------------------------ load
    def _load(self) -> dict[str, BuildingDef]:
        defs: dict[str, BuildingDef] = {}
        files = {}
        for root in self.ctx.override_roots(BUILDINGS_DIR):
            for file in (root / BUILDINGS_DIR).glob("*.txt"):
                files[file.name.casefold()] = file
        for filename in sorted(files):
            try:
                block = parse_file(files[filename])
            except Exception:
                continue
            buildings = block.get_block("buildings")
            if buildings is not None:
                for pair in buildings.pairs():
                    if isinstance(pair.value, Block):
                        defs[pair.key] = self._parse_building(pair.key, pair.value)
        return defs

    @staticmethod
    def _parse_building(name: str, body: Block) -> BuildingDef:
        scope = "state"
        max_level = 15
        shares = False
        cap = body.get_block("level_cap")
        if cap is not None:
            pmax = cap.get("province_max")
            smax = cap.get("state_max")
            if isinstance(pmax, Scalar):
                scope = "province"
                max_level = _to_int(pmax, max_level)
            elif isinstance(smax, Scalar):
                max_level = _to_int(smax, max_level)
            sh = cap.get("shares_slots")
            if isinstance(sh, Scalar):
                shares = sh.as_bool()
        ml = body.get("max_level")
        if isinstance(ml, Scalar):
            max_level = _to_int(ml, max_level)
        coastal = False
        oc = body.get("only_costal")     # sic — the game key is misspelled
        if isinstance(oc, Scalar):
            coastal = oc.as_bool()
        frame = 0
        fr = body.get("icon_frame")
        if isinstance(fr, Scalar):
            frame = _to_int(fr, 0)
        return BuildingDef(name=name, scope=scope, max_level=max_level,
                           only_coastal=coastal, shares_slots=shares,
                           icon_frame=frame)


def _to_int(scalar: Scalar, default: int) -> int:
    return scalar.as_int(default)
