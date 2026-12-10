"""Pick and version-check upstream releases mirrored as macOS builds.

This is used by .github/workflows/mirror-upstream.yml. The picker is deliberately
conservative: it only accepts published, non-prerelease upstream tags with numeric
versions, and it skips any upstream tag that already has a matching fork release.
"""

import argparse
import json
import re
from pathlib import Path

TAG_RE = re.compile(r"^v(\d+(?:\.\d+){0,2})(?:[-+][0-9A-Za-z._-]+)?$")
VERSION_LINE = re.compile(r'(?m)^APP_VERSION = "[^"]*"$')


def version_of(tag: str):
    match = TAG_RE.fullmatch(str(tag or ""))
    return match.group(1) if match else None


def mirror_tag(tag: str) -> str:
    return tag if tag.endswith("-mac") else f"{tag}-mac"


def _sort_key(release):
    numbers = tuple(int(part) for part in version_of(release.get("tag_name")).split("."))
    return numbers, str(release.get("published_at") or release.get("created_at") or "")


def pick(upstream_releases, mirror_releases):
    """Mirror the newest published upstream release, unless it is already mirrored.

    Deliberately never backfills older releases: after v1.9 is mirrored, an older
    unmirrored v1.8 must not become a second, downgrade-shaped macOS release.
    """
    known = {row.get("tag_name") for row in mirror_releases}
    published = [
        release for release in upstream_releases
        if isinstance(release, dict) and not release.get("draft")
        and not release.get("prerelease") and version_of(release.get("tag_name"))
    ]
    if not published:
        return {}
    newest = max(published, key=_sort_key)
    tag = newest["tag_name"]
    if mirror_tag(tag) in known:
        return {}
    return {
        "tag": tag,
        "version": version_of(tag),
        "mirror_tag": mirror_tag(tag),
        "name": newest.get("name") or tag,
        "published_at": newest.get("published_at") or newest.get("created_at"),
        "html_url": newest.get("html_url"),
    }


def stamp_version(path, version: str) -> None:
    """Set the launcher's source version, keeping the line the layout test expects."""
    if not version_of(f"v{version}"):
        raise ValueError(f"invalid numeric version: {version}")
    path = Path(path)
    text = path.read_text(encoding="utf-8")
    updated, count = VERSION_LINE.subn(f'APP_VERSION = "{version}"', text, count=1)
    if count != 1:
        raise ValueError(f"no APP_VERSION line found in {path}")
    path.write_text(updated, encoding="utf-8")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    pick_cmd = commands.add_parser("pick", help="Print the next upstream release as JSON.")
    pick_cmd.add_argument("--upstream", type=Path, required=True,
                          help="JSON array from the upstream releases API.")
    pick_cmd.add_argument("--mirror", type=Path, required=True,
                          help="JSON array from this fork's releases API.")
    stamp_cmd = commands.add_parser("stamp", help="Write APP_VERSION in version.py.")
    stamp_cmd.add_argument("--version", required=True)
    stamp_cmd.add_argument("--path", type=Path, default=Path("crit_launcher/version.py"))
    args = parser.parse_args()
    if args.command == "pick":
        upstream = json.loads(args.upstream.read_text(encoding="utf-8"))
        mirror = json.loads(args.mirror.read_text(encoding="utf-8"))
        print(json.dumps(pick(upstream, mirror), sort_keys=True))
    else:
        stamp_version(args.path, args.version)


if __name__ == "__main__":
    main()
