"""Static paths and HOI4 layout constants.

`Paths` resolves application resources relative to the project root so the app
works regardless of the current working directory. `GAME_DIRS` describes where,
*inside a mod*, each kind of content lives — used by editors to read/generate files.
"""
from __future__ import annotations

import sys
from pathlib import Path

# Project root = parent of the `anka` package directory. In a PyInstaller
# bundle read-only resources live in the extraction dir (_MEIPASS) while
# user-writable files (settings, saved blocks) go next to the executable.
_FROZEN = getattr(sys, "frozen", False)
_ROOT = Path(getattr(sys, "_MEIPASS")) if _FROZEN else Path(__file__).resolve().parents[2]
_WRITABLE_ROOT = Path(sys.executable).resolve().parent if _FROZEN else _ROOT

# Basic constants
VERSION = "1.0"

class Paths:
    ROOT: Path = _WRITABLE_ROOT
    IMAGES: Path = _ROOT / "images"
    LOCALES: Path = _ROOT / "locales"
    SETTINGS_FILE: Path = _WRITABLE_ROOT / "settings.json"

    # Standard app images (with graceful fallback handled by the loader).
    LOGO: Path = IMAGES / "New_logo.png"
    LOGO_SMALL: Path = IMAGES / "logo_small.png"
    NO_LOGO: Path = IMAGES / "no_logo.png"


class GAME_DIRS:
    """Relative paths inside a HOI4 mod (or the base game) for each content type."""

    DESCRIPTOR = "descriptor.mod"
    COUNTRY_TAGS = "common/country_tags"
    COUNTRY_TAGS_FILE = "common/country_tags/00_countries.txt"
    COUNTRY_COLORS = "common/countries/colors.txt"
    COUNTRY_COSMETIC = "common/countries/cosmetic.txt"
    COUNTRIES = "common/countries"
    IDEOLOGIES = "common/ideologies"
    BUILDINGS = "common/buildings"
    NATIONAL_FOCUS = "common/national_focus"
    IDEAS = "common/ideas"
    IDEA_TAGS = "common/idea_tags"
    HISTORY_COUNTRIES = "history/countries"
    HISTORY_STATES = "history/states"
    CHARACTERS = "common/characters"
    DECISIONS = "common/decisions"
    DECISION_CATEGORIES = "common/decisions/categories"
    DYNAMIC_MODIFIERS = "common/dynamic_modifiers"
    EVENTS = "events"
    LOCALISATION = "localisation"
    INTERFACE = "interface"
    TECHNOLOGIES = "common/technologies"
    TECHNOLOGY_TAGS = "common/technology_tags"
    EQUIPMENT = "common/units/equipment"
    AI_FOCUSES = "common/ai_focuses"
    DOCTRINES = "common/doctrines"
    GFX_FLAGS = "gfx/flags"
    GFX_GOALS = "gfx/interface/goals"        # focus icons
    GFX_DECISIONS = "gfx/interface/decisions"  # decision icons
    GFX_IDEAS = "gfx/interface/ideas"
    GFX_EVENTS = "gfx/event_pictures"
    GFX_LEADERS = "gfx/leaders"              # country-leader portraits
    GFX_TECHNOLOGIES = "gfx/interface/technologies"  # tech icons (GFX_<id>_medium)
    GFX_ARCHETYPES = "gfx/interface/archetypes"   # equipment pictures (GFX_<pic>_medium)
    GFX_IDEOLOGIES = "gfx/interface/ideologies"   # ideology/sub-ideology icons


# HOI4 flag dimensions (TGA, RGBA). Order matters: (folder-relative path, size).
FLAG_SIZES = {
    "": (82, 52),          # large flag at gfx/flags/<TAG>.tga
    "medium": (41, 26),
    "small": (10, 7),
}

# Focus / idea / decision icon canonical sizes for generated DDS sprites.
FOCUS_ICON_SIZE = (100, 88)
IDEA_ICON_SIZE = (63, 50)
DECISION_ICON_SIZE = (33, 32)   # matches vanilla gfx/interface/decisions/*.dds
LEADER_PORTRAIT_SIZE = (156, 210)   # large country-leader portrait
EVENT_PICTURE_SIZE = (355, 140)     # typical event picture size (reference only:
                                    # imports keep the original dimensions —
                                    # vanilla event pictures vary in size)

SUPPORTED_IMPORT_FORMATS = (".png", ".jpg", ".jpeg", ".bmp", ".tga", ".dds", ".gif", ".webp")

# Localisation languages HOI4 ships with (folder + ``_l_<lang>`` filename suffix).
HOI4_LANGUAGES = (
    "english", "russian", "german", "french", "spanish", "polish",
    "portuguese", "japanese", "simp_chinese", "korean", "braz_por", "turkish",
)
