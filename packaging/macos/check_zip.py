"""Check that a macOS update zip holds exactly one signed-looking app bundle and nothing else.

    python packaging/macos/check_zip.py dist-macos/CritLauncher-macOS-arm64.zip [CritLauncher]
"""

import os
import stat
import sys
import zipfile
from pathlib import PurePosixPath


def check(path, name="CritLauncher"):
    root = f"{name}.app/"
    required = {root + "Contents/Info.plist", root + "Contents/MacOS/" + name,
                root + "Contents/_CodeSignature/CodeResources"}
    with zipfile.ZipFile(path) as zf:
        bad = zf.testzip()
        if bad:
            raise ValueError(f"corrupt member {bad}")
        names = zf.namelist()
        links = set()
        for n in names:
            parts = PurePosixPath(n).parts
            if (not n.startswith(root) or n.startswith("/") or "\\" in n or ".." in parts
                    or any(p.startswith("._") or p in ("__MACOSX", ".DS_Store") for p in parts)):
                raise ValueError(f"unexpected zip entry {n!r}")
            mode = zf.getinfo(n).external_attr >> 16
            if stat.S_ISLNK(mode):
                target = zf.read(n).decode("utf-8")
                joined = os.path.normpath("/".join((*parts[:-1], target)))
                if (not target or target.startswith("/") or "\\" in target
                        or (joined != root.rstrip("/") and not joined.startswith(root))):
                    raise ValueError(f"unsafe symlink target in {n!r}: {target!r}")
                links.add(parts)
        for n in names:
            parts = PurePosixPath(n).parts
            if any(parts[:index] in links for index in range(1, len(parts))):
                raise ValueError(f"zip entry is nested beneath a symlink: {n!r}")
        missing = required - set(names)
        if missing:
            raise ValueError(f"missing {sorted(missing)}")
        mode = zf.getinfo(root + "Contents/MacOS/" + name).external_attr >> 16
        if not mode & stat.S_IXUSR:
            raise ValueError("the app executable lost its executable bit")
    print(f"OK {path}: {len(names)} entries, single top-level {root}")


if __name__ == "__main__":
    if len(sys.argv) not in (2, 3):
        raise SystemExit(__doc__)
    try:
        check(*sys.argv[1:])
    except (OSError, ValueError, zipfile.BadZipFile) as exc:
        raise SystemExit(f"error: {exc}")
