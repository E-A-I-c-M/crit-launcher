"""The launcher version. Packaging scripts read this line, so keep the format."""

import re as _re

APP_VERSION = "1.0.0"
# The first macOS release. Frozen builds replace this with the tag stamped into
# Info.plist; a zip update has to know the full label (``v1.0.1-mac``) even though
# macOS's CFBundleShortVersionString only accepts the numeric part.
RELEASE_TAG = "v1.0.0-mac"


def _packaged_macos_tag():
    """The release tag CI stamped into the app bundle, if this is a frozen macOS build."""
    import sys
    from pathlib import Path

    if sys.platform != "darwin" or not getattr(sys, "frozen", False):
        return None
    executable = Path(sys.executable).resolve()
    bundle = next((p for p in executable.parents if p.suffix.lower() == ".app"), None)
    if bundle is None:
        return None
    try:
        import plistlib

        with (bundle / "Contents" / "Info.plist").open("rb") as handle:
            info = plistlib.load(handle)
    except (OSError, ValueError, plistlib.InvalidFileException):
        return None
    tag = str(info.get("CritLauncherReleaseTag") or "").strip()
    if not tag or any(char.isspace() for char in tag):
        return None
    return tag


def _numeric_version(tag: str):
    match = _re.match(r"^v?(\d+(?:\.\d+){0,2})", tag or "")
    return match.group(1) if match else None


_packaged_tag = _packaged_macos_tag()
if _packaged_tag:
    RELEASE_TAG = _packaged_tag
    APP_VERSION = _numeric_version(_packaged_tag) or APP_VERSION
