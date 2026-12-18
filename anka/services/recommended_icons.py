"""Contextual rules for sprite and texture pickers, independent of Tk."""
from __future__ import annotations

from pathlib import Path

from PIL import Image

from ..config.constants import SUPPORTED_IMPORT_FORMATS
from ..core.gfx import SpriteAsset

# A texture-directory match also finds artwork with unconventional names.
PROFILES = {
    "technology": (("gfx_technology_", "gfx_tech_"), ("/technologies/", "/techtree/")),
    "tech_tab": (("gfx_technology_", "gfx_tech_"), ("/technologies/", "/techtree/")),
    "equipment": ((), ("/technologies/", "/archetypes/", "/equipment/", "/equipmentdesigner/")),
    "focus": (("gfx_focus_", "gfx_goal_"), ("/goals/",)),
    "decision": (("gfx_decision_",), ("/decisions/", "/decisionview/")),
    "category": (("gfx_decision_cat_", "gfx_decision_category_"), ("/decisions/",)),
    "idea": (("gfx_idea_",), ("/ideas/",)),
    "dynamic_modifier": (("gfx_dynamic_modifier_", "gfx_idea_"), ("/ideas/",)),
    "event": (("gfx_report_event_", "gfx_news_event_"), ("/event_pictures/", "/news_events/")),
    "ideology": (("gfx_ideology_",), ("/ideologies/",)),
    "portrait": (("gfx_portrait_",), ("/leaders/", "/portraits/")),
    "advisor": (("gfx_idea_", "gfx_portrait_"), ("/advisors/", "/leaders/", "/portraits/")),
    "flag": ((), ("/flags/",)),
    "doctrine": (("gfx_doctrine_",), ("/doctrines/",)),
    "tech_sharing": (("gfx_technology_sharing_",), ("/technology_sharing/", "/technologies/")),
    "balance": (("gfx_bop_",), ("/bop/",)),
    "bookmark": (("gfx_select_date_",), ("/bookmarks/",)),
}


def icon_rank(asset: SpriteAsset, profile: str | None, prefixes=(),
              technology_ids=frozenset()) -> int:
    """0 is an exact field match; 1 is relevant; 2 is available in All Sprites."""
    name = asset.name.casefold()
    path = "/" + asset.texture.replace("\\", "/").casefold().lstrip("/")
    profile_prefixes, dirs = PROFILES.get(profile, ((), ()))
    if profile == "tech_tab" and (
            ("/techtree/" in path or "/technologies/" in path) and
            name.endswith(("_tab", "_tab_large"))):
        return 0
    if prefixes and name.startswith(prefixes):
        return 0
    if profile in ("technology", "tech_tab", "equipment") and (
            name.startswith("gfx_") and name.endswith("_medium")):
        tech = name[4:-7]
        custom = tech.split("_", 1)
        if (tech in technology_ids or
                len(custom) == 2 and len(custom[0]) == 3 and custom[1] in technology_ids):
            return 0 if profile == "technology" else 1
    if name.startswith(profile_prefixes) or any(part in path for part in dirs):
        return 1
    if not profile and not prefixes:
        return 1
    return 2


def catalog(assets, profile=None, prefixes=(), technology_ids=()):
    prefixes = tuple(p.casefold() for p in prefixes if p.casefold() != "gfx_")
    if profile is None and prefixes:
        profile = next((kind for kind, (values, _) in PROFILES.items()
                        if any(p in values for p in prefixes)), None)
    ids = frozenset(t.casefold() for t in technology_ids)
    result = [(icon_rank(a, profile, prefixes, ids), a)
              for a in assets if not a.name.casefold().endswith("_shine")]
    return sorted(result, key=lambda row: (row[0], row[1].name.casefold()))


def matches(candidates, query: str, *, recommended: bool):
    terms = query.casefold().split()
    return [asset for rank, asset in candidates
            if (not recommended or rank < 2)
            and all(word in (asset.name + " " + asset.texture).casefold() for word in terms)]


def texture_assets(roots, directory: str, *, recursive=False) -> tuple[SpriteAsset, ...]:
    """Unregistered textures (such as flags) with mod precedence."""
    files = {}
    for root in roots:
        folder = root / directory
        candidates = folder.rglob("*") if recursive else folder.glob("*")
        for path in candidates:
            if path.suffix.casefold() in SUPPORTED_IMPORT_FORMATS and path.is_file():
                rel = path.relative_to(root).as_posix()
                files[rel.casefold()] = SpriteAsset(path.stem, path, rel)
    return tuple(files.values())


def load_frame(path: Path, frames: int, bounds=None) -> Image.Image:
    """Load the first cell of a HOI4 horizontal strip, not the whole atlas."""
    with Image.open(path) as source:
        if source.width * source.height > 48_000_000:
            raise ValueError("Texture is too large to preview.")
        if 1 < frames <= source.width:
            image = source.crop((0, 0, source.width // frames, source.height)).convert("RGBA")
        else:
            image = source.convert("RGBA")
    if bounds is not None:
        image.thumbnail(bounds, Image.Resampling.LANCZOS)
    return image
