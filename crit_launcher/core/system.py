"""Operating-system helpers: OS/arch names, child-process environment, opening folders."""

import os
import platform
import subprocess
import sys
from pathlib import Path

from ..config.paths import IS_LINUX, IS_OSX


CREATE_NO_WINDOW = 0x08000000 if os.name == "nt" else 0

_APPLE_SILICON = None
_BINARY_ARCH_CACHE: dict = {}


def install_clean_env_popen() -> None:
    """Frozen Linux/macOS builds: make every subprocess start with a clean environment."""
    if not ((IS_LINUX or IS_OSX) and getattr(sys, "frozen", False)):
        return
    if getattr(subprocess.Popen, "_crit_clean_env", False):
        return
    _RealPopen = subprocess.Popen

    class _CleanEnvPopen(_RealPopen):
        _crit_clean_env = True

        # Qt WebEngine starts its own helper processes natively, so this only affects
        # programs launched from Python.
        def __init__(self, *args, env=None, **kwargs):
            super().__init__(*args, env=_clean_child_env(env), **kwargs)

    subprocess.Popen = _CleanEnvPopen


def _clean_child_env(env=None) -> dict:
    """Environment for programs we start (Java, xdg-open, ...).

    A PyInstaller/AppImage build points LD_LIBRARY_PATH (Linux) or DYLD_LIBRARY_PATH
    (macOS) at its own bundled libraries, which can break system programs and
    Minecraft's natives. Restore the original value or drop it.
    """
    base = dict(os.environ if env is None else env)
    if "LD_LIBRARY_PATH_ORIG" in base:
        base["LD_LIBRARY_PATH"] = base["LD_LIBRARY_PATH_ORIG"]
    else:
        base.pop("LD_LIBRARY_PATH", None)
    base.pop("LD_LIBRARY_PATH_ORIG", None)
    if IS_OSX:
        # The macOS bootloader points these at the bundle's own dylibs; inherited by Java
        # they can make it load libraries from the app instead of its runtime.
        for key in ("DYLD_LIBRARY_PATH", "DYLD_FRAMEWORK_PATH", "DYLD_INSERT_LIBRARIES"):
            base.pop(key, None)
    meipass = str(getattr(sys, "_MEIPASS", ""))
    for key in list(base):
        value = base[key]
        if key in ("_MEIPASS2", "PYINSTALLER_RESET_ENVIRONMENT") or (
                key.startswith(("QT_", "QTWEBENGINE_", "QML")) and meipass and meipass in value):
            base.pop(key, None)
    return base


def apple_silicon() -> bool:
    """True on Apple Silicon, including when this Python itself runs translated by Rosetta.

    ``platform.machine()`` reports x86_64 in a Rosetta process, which would otherwise make
    the launcher pick Intel runtimes and Intel game natives on an arm64 Mac.
    """
    global _APPLE_SILICON
    if _APPLE_SILICON is None:
        _APPLE_SILICON = False
        if IS_OSX:
            try:
                out = subprocess.run(["sysctl", "-n", "hw.optional.arm64"], capture_output=True,
                                     timeout=5, creationflags=CREATE_NO_WINDOW)
                _APPLE_SILICON = out.stdout.strip() == b"1"
            except Exception:
                _APPLE_SILICON = False
    return _APPLE_SILICON


def current_os_name() -> str:
    system = platform.system().lower()
    if system.startswith("win"):
        return "windows"
    if system == "darwin":
        return "osx"
    return "linux"


def current_arch() -> str:
    if IS_OSX and apple_silicon():
        return "arm64"
    machine = platform.machine().lower()
    if machine in ("amd64", "x86_64"):
        return "64"
    if machine in ("x86", "i386", "i686"):
        return "32"
    if "arm64" in machine or "aarch64" in machine:
        return "arm64"
    return "64"


def binary_arch(path) -> set:
    """CPU architectures a Mach-O binary contains (macOS), or an empty set if unknown.

    Used to tell a native arm64 Java from an Intel one that only runs under Rosetta.
    """
    key = str(path)
    if key in _BINARY_ARCH_CACHE:
        return _BINARY_ARCH_CACHE[key]
    archs = set()
    if IS_OSX:
        for argv in (["lipo", "-archs", key], ["file", "-b", key]):
            try:
                out = subprocess.run(argv, capture_output=True, text=True, errors="replace",
                                     timeout=10, creationflags=CREATE_NO_WINDOW)
            except (OSError, subprocess.SubprocessError):
                continue
            text = (out.stdout or "").strip().lower()
            if out.returncode != 0 or not text:
                continue
            if not any(token in text for token in ("arm64", "x86_64", "i386")):
                continue
            for token in ("arm64", "x86_64", "i386"):
                if token in text:
                    archs.add(token)
            break
    _BINARY_ARCH_CACHE[key] = archs
    return archs


def classpath_sep() -> str:
    return ";" if current_os_name() == "windows" else ":"


def open_in_file_manager(path: Path):
    path.mkdir(parents=True, exist_ok=True)
    if current_os_name() == "windows":
        os.startfile(str(path))
    elif current_os_name() == "osx":
        subprocess.Popen(["open", str(path)])
    else:
        subprocess.Popen(["xdg-open", str(path)])
