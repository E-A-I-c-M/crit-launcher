"""Release notes, upstream version checks and the macOS mirror location."""

import re

from ..config.paths import DATA_DIR


# Release notes and version numbers come from the official launcher. macOS zip
# assets are built and signed by this fork because the official releases don't
# ship one (yet).
CHANGELOG_REPO = "snigglaberry/crit-launcher"
MACOS_RELEASE_REPO = "E-A-I-c-M/crit-launcher"


def _version_tuple(tag) -> tuple:
    nums = [int(n) for n in re.findall(r"\d+", str(tag or ""))]
    while len(nums) > 1 and nums[-1] == 0:
        nums.pop()
    return tuple(nums) or (0,)


CHANGELOG_CACHE = DATA_DIR / "changelog_cache.json"
_CHANGELOG_SOURCE = f"{CHANGELOG_REPO}|{MACOS_RELEASE_REPO}"
_changelog_mem = {"at": 0.0, "value": None, "source": None}
