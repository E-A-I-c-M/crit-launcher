"""Where the app lives and where its data lives; every path in the launcher comes from here."""

import os
import sys
from pathlib import Path


# crit_launcher/config/paths.py -> crit_launcher/config -> crit_launcher -> <project root>
PROJECT_ROOT = Path(__file__).resolve().parents[2]
# The script `python crit.py` runs; shortcuts created from a source checkout point at it.
ENTRY_SCRIPT = PROJECT_ROOT / "crit.py"


def _resource_dir() -> Path:
    """Folder holding index.html and assets/ (the PyInstaller bundle when frozen)."""
    if getattr(sys, "frozen", False):
        return Path(sys._MEIPASS)
    return PROJECT_ROOT


def _app_dir() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return PROJECT_ROOT


RESOURCE_DIR = _resource_dir()
APP_DIR = _app_dir()

IS_WINDOWS = os.name == "nt"
IS_LINUX = sys.platform.startswith("linux")
IS_OSX = sys.platform == "darwin"
IS_MACOS = IS_OSX        # the same platform, under the name the macOS code reads better with


def _default_data_dir() -> Path:
    """Windows keeps data beside the exe. Linux and macOS run the app from a read-only
    image or bundle (AppImage mount, .app in /Applications), so their data goes to the
    user's own application data folder instead."""
    if IS_LINUX:
        base = os.environ.get("XDG_DATA_HOME") or str(Path.home() / ".local" / "share")
        return Path(base) / "crit-launcher"
    if IS_OSX:
        return Path.home() / "Library" / "Application Support" / "crit-launcher"
    return APP_DIR / "launcher_data"


DATA_DIR = Path(os.environ.get("CRIT_LAUNCHER_DATA", str(_default_data_dir())))
INSTANCES_DIR = DATA_DIR / "instances"
# Bedrock's launcher-managed files belong to this same installation's data directory.
BEDROCK_DIR = DATA_DIR / "bedrock"
BEDROCK_INSTANCES_DIR = BEDROCK_DIR / "instances"
BEDROCK_CACHE_DIR = BEDROCK_DIR / "cache"
HORIZON_DATA_DIR = DATA_DIR / "horizon"
VERSIONS_DIR = DATA_DIR / "versions"
LIBRARIES_DIR = DATA_DIR / "libraries"
ASSETS_DIR = DATA_DIR / "assets"
ASSET_OBJECTS_DIR = ASSETS_DIR / "objects"
ASSET_INDEXES_DIR = ASSETS_DIR / "indexes"
RUNTIME_DIR = DATA_DIR / "runtime"
TMP_DIR = DATA_DIR / "tmp"
SKINS_DIR = DATA_DIR / "skins"
INSTANCE_ICONS_DIR = DATA_DIR / "instance_icons"
SERVERS_DIR = DATA_DIR / "servers"
E4MC_DIR = DATA_DIR / "e4mc"

# Compiled builds unpack index.html into DATA_DIR/web so assets/ can sit beside it.
PAGE_DIR = DATA_DIR / "web" if getattr(sys, "frozen", False) else RESOURCE_DIR

ACCOUNTS_FILE = DATA_DIR / "accounts.json"
SETTINGS_FILE = DATA_DIR / "settings.json"
LOG_FILE = DATA_DIR / "launcher.log"


def _vanilla_game_dir() -> Path:
    """Mojang's own Minecraft folder (``.minecraft``) for this platform.

    Import scanners and Java discovery both read it, so the per-platform location lives
    here once instead of being spelled out in each of them. Crit never owns this folder:
    it is only a source of instances and runtimes, so it is not created by ensure_data_dirs().
    """
    if IS_WINDOWS:
        appdata = os.environ.get("APPDATA")
        base = Path(appdata) if appdata else Path.home() / "AppData" / "Roaming"
        return base / ".minecraft"
    if IS_OSX:
        return Path.home() / "Library" / "Application Support" / "minecraft"
    return Path.home() / ".minecraft"


VANILLA_GAME_DIR = _vanilla_game_dir()
# The official launcher's managed Java runtimes (jre-legacy, java-runtime-gamma, ...).
VANILLA_RUNTIME_DIR = VANILLA_GAME_DIR / "runtime"


def ensure_data_dirs() -> None:
    """Create the data layout. Called once from bootstrap.init(); importing this module has no side effects."""
    for _d in (DATA_DIR, INSTANCES_DIR, BEDROCK_DIR, BEDROCK_INSTANCES_DIR, BEDROCK_CACHE_DIR,
               VERSIONS_DIR, LIBRARIES_DIR, ASSETS_DIR, ASSET_OBJECTS_DIR, ASSET_INDEXES_DIR,
               RUNTIME_DIR, TMP_DIR, SKINS_DIR, INSTANCE_ICONS_DIR, PAGE_DIR, SERVERS_DIR,
               E4MC_DIR):
        _d.mkdir(parents=True, exist_ok=True)
