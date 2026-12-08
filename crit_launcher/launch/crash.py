"""Reading crash output and explaining it."""

import os
import re
from pathlib import Path

from ..core.system import current_os_name


def _log_tail(path: Path, max_bytes: int = 4000) -> str:
    try:
        with open(path, "rb") as f:
            f.seek(0, os.SEEK_END)
            size = f.tell()
            f.seek(max(0, size - max_bytes))
            return f.read().decode("utf-8", "replace")
    except OSError:
        return ""


def _explain_macos_failure(tail: str):
    """The macOS-specific reason in a crash tail, or None when it looks like a normal crash.

    Apple Silicon made two failures common: natives built for the other CPU (the linker and
    LWJGL both refuse them) and LWJGL 3 not starting on the main thread.
    """
    if current_os_name() != "osx":
        return None
    lowered = tail.lower()
    if "no lwjgl in java.library.path" in lowered or (
            "unsatisfiedlinkerror" in lowered and ("lwjgl" in lowered or ".dylib" in lowered)):
        return ("Minecraft's macOS natives didn't load. 1.19 and newer ship Apple Silicon "
                "natives; older versions only have Intel natives, so they need an Intel Java "
                "running under Rosetta 2 (or play 1.19 or newer).")
    if "incompatible architecture" in lowered or "wrong architecture" in lowered or (
            "mach-o" in lowered and ("x86_64" in lowered or "arm64" in lowered)):
        return ("Java and Minecraft's natives have different CPU architectures. On Apple "
                "Silicon choose an arm64 Java in Settings; for versions with Intel-only "
                "natives choose an Intel Java running under Rosetta 2.")
    if "-xstartonfirstthread" in lowered or (
            "glfw" in lowered and ("main thread" in lowered or "nsapp" in lowered)):
        return ("Minecraft has to start on the main thread on macOS, but this instance's "
                "launch arguments don't include -XstartOnFirstThread. Re-create the instance "
                "so Crit Launcher writes modern launch arguments for it.")
    if "failed to create window" in lowered or "glfw error" in lowered:
        return ("Minecraft couldn't open a window on macOS. Make sure the Java runtime "
                "matches this Mac's CPU (an arm64 Java on Apple Silicon), then try again.")
    return None


def _explain_crash(tail: str) -> str:
    if "UnsupportedClassVersionError" in tail or "class file version" in tail:
        return "This Minecraft version needs a newer Java. Clear the custom Java path in Settings so Crit Launcher can pick one."
    if "Could not create the Java Virtual Machine" in tail or "Invalid maximum heap size" in tail:
        return "Java couldn't start with that memory setting. Try lowering the allocated memory in Settings."
    if "ClassNotFoundException" in tail or "NoClassDefFoundError" in tail:
        return "A library is missing. Delete the instance's files by re-installing it, then try again."
    mac_hint = _explain_macos_failure(tail)
    if mac_hint:
        return mac_hint
    lines = [ln.strip() for ln in tail.splitlines() if ln.strip()]
    for line in reversed(lines):
        if line.startswith("at ") or line.startswith("..."):
            continue
        match = re.match(r"^(?:[A-Za-z0-9_.$]+(?:Exception|Error)):\s*(.+)$", line)
        if match:
            return match.group(1).strip()[:220]
        if re.search(r"(Exception|Error|Caused by:)", line):
            return line[:220]
    for line in reversed(lines):
        if not line.startswith("at "):
            return line[:220]
    return "Check launch_output.log in the instance folder."
