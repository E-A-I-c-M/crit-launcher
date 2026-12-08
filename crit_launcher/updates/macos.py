"""Installing a downloaded macOS update without damaging the running app.

The update is a signed zip containing one ``CritLauncher.app``. We validate every
zip entry, extract into a staging folder beside the installed app (same volume,
so the swap is atomic), verify the bundle and its code signature, then rename the
old bundle aside and put the new one in place. If anything fails, the old bundle
is restored before the error reaches the user.
"""

import os
import plistlib
import shutil
import stat
import subprocess
import sys
import time
import zipfile
from pathlib import Path, PurePosixPath

from .constants import MACOS_BUNDLE_NAME


class MacUpdateError(RuntimeError):
    """An update could not be installed safely."""


# Generous limits for a PyInstaller app, small enough to stop zip bombs.
MAX_ARCHIVE_BYTES = 2 * 1024 ** 3
MAX_EXTRACTED_BYTES = 4 * 1024 ** 3
MAX_MEMBERS = 30_000
MAX_SYMLINK_BYTES = 4096


def current_app_bundle(executable=None):
    """The .app wrapper containing the running executable, or None in a source checkout."""
    path = Path(executable or sys.executable)
    try:
        path = path.resolve()
    except OSError:
        return None
    for parent in path.parents:
        if parent.suffix.lower() != ".app":
            continue
        if (parent / "Contents" / "MacOS").is_dir():
            return parent
    return None


def _read_info(app: Path) -> dict:
    info_path = app / "Contents" / "Info.plist"
    try:
        with info_path.open("rb") as handle:
            info = plistlib.load(handle)
    except (OSError, ValueError, plistlib.InvalidFileException) as exc:
        raise MacUpdateError(f"The update isn't a valid macOS app: {exc}") from exc
    if not isinstance(info, dict):
        raise MacUpdateError("The update's Info.plist isn't a dictionary.")
    return info


def app_executable(app: Path) -> Path:
    info = _read_info(app)
    name = str(info.get("CFBundleExecutable") or "").strip()
    if not name or "/" in name or "\\" in name or name in (".", ".."):
        raise MacUpdateError("The update's Info.plist has no valid CFBundleExecutable.")
    executable = app / "Contents" / "MacOS" / name
    if not executable.is_file() or executable.is_symlink():
        raise MacUpdateError(f"The update is missing its executable: {executable.name}")
    if not os.access(executable, os.X_OK):
        raise MacUpdateError(f"The update's executable isn't executable: {executable.name}")
    return executable


def verify_app_bundle(app: Path, check_signature: bool = True) -> None:
    """Check the bundle structure and, on macOS, its code signature."""
    app = Path(app)
    if not app.is_dir() or app.is_symlink() or app.suffix.lower() != ".app":
        raise MacUpdateError(f"The update doesn't contain a {MACOS_BUNDLE_NAME} bundle.")
    app_executable(app)
    if not (app / "Contents" / "Resources").is_dir():
        raise MacUpdateError("The update is missing Contents/Resources.")
    if check_signature:
        _codesign_verify(app)


def _codesign_verify(app: Path) -> None:
    codesign = Path("/usr/bin/codesign")
    if not codesign.exists():
        raise MacUpdateError("macOS codesign isn't available, so the update wasn't installed.")
    try:
        result = subprocess.run(
            [str(codesign), "--verify", "--deep", "--strict", str(app)],
            capture_output=True, text=True, timeout=120,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise MacUpdateError(f"The update's code signature couldn't be checked: {exc}") from exc
    if result.returncode != 0:
        detail = (result.stderr or result.stdout or "").strip().splitlines()
        reason = detail[-1] if detail else "signature verification failed"
        raise MacUpdateError(f"The update's code signature isn't valid: {reason}")


def clear_quarantine(path: Path) -> None:
    """Remove quarantine and other extended attributes from a freshly extracted bundle."""
    xattr = Path("/usr/bin/xattr")
    if not xattr.exists():
        raise MacUpdateError("macOS xattr isn't available, so the update wasn't installed.")
    try:
        result = subprocess.run(
            [str(xattr), "-cr", str(path)], capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise MacUpdateError(f"The update's quarantine attribute couldn't be cleared: {exc}") from exc
    if result.returncode != 0:
        detail = (result.stderr or result.stdout or "").strip()
        raise MacUpdateError(f"The update's quarantine attribute couldn't be cleared: {detail}")


def _member_parts(info: zipfile.ZipInfo):
    name = info.filename
    if not name or "\x00" in name or "\\" in name:
        raise MacUpdateError("The update contains an invalid file name.")
    path = PurePosixPath(name)
    if path.is_absolute() or ".." in path.parts:
        raise MacUpdateError(f"The update contains an unsafe path: {name}")
    parts = tuple(part for part in path.parts if part not in ("", "."))
    if not parts:
        return ()
    if parts[0] != MACOS_BUNDLE_NAME:
        raise MacUpdateError(
            f"The update must contain only {MACOS_BUNDLE_NAME}/, not {parts[0]!r}.")
    return parts


def _link_target(parts, target: str) -> str:
    if not target or "\x00" in target or target.startswith("/") or "\\" in target:
        raise MacUpdateError("The update contains an unsafe symbolic link.")
    joined = os.path.normpath("/".join((*parts[:-1], target)))
    if joined in (".", "..") or joined.startswith("../") or joined == MACOS_BUNDLE_NAME:
        if joined != MACOS_BUNDLE_NAME:
            raise MacUpdateError("The update contains a symbolic link that leaves the app bundle.")
    if joined != MACOS_BUNDLE_NAME and not joined.startswith(MACOS_BUNDLE_NAME + "/"):
        raise MacUpdateError("The update contains a symbolic link that leaves the app bundle.")
    return target


def _inspect_archive(archive: Path):
    """Validate the archive layout and return (zipfile, entries, symlinks)."""
    try:
        if archive.stat().st_size > MAX_ARCHIVE_BYTES:
            raise MacUpdateError("The downloaded update is unexpectedly large.")
        zf = zipfile.ZipFile(archive)
    except (OSError, zipfile.BadZipFile) as exc:
        raise MacUpdateError(f"The downloaded update isn't a valid zip: {exc}") from exc
    entries, symlinks, seen = [], [], set()
    total = 0
    try:
        infos = zf.infolist()
        if len(infos) > MAX_MEMBERS:
            raise MacUpdateError("The update contains too many files.")
        for info in infos:
            if info.flag_bits & 0x1:
                raise MacUpdateError("The update zip is encrypted, which isn't supported.")
            parts = _member_parts(info)
            if not parts:
                continue
            key = "/".join(parts).casefold()
            if key in seen:
                raise MacUpdateError(f"The update contains duplicate paths: {'/'.join(parts)}")
            seen.add(key)
            mode = (info.external_attr >> 16) & 0o170777
            is_symlink = stat.S_ISLNK(mode)
            is_dir = info.is_dir() or stat.S_ISDIR(mode)
            if is_symlink:
                if info.file_size > MAX_SYMLINK_BYTES:
                    raise MacUpdateError("The update contains an oversized symbolic link.")
                target = zf.read(info).decode("utf-8")
                _link_target(parts, target)
                symlinks.append((parts, target))
                entries.append((parts, info, "link", target))
                continue
            total += info.file_size
            if total > MAX_EXTRACTED_BYTES:
                raise MacUpdateError("The update expands to an unexpectedly large size.")
            entries.append((parts, info, "dir" if is_dir else "file", None))
    except Exception:
        zf.close()
        raise
    if not entries:
        raise MacUpdateError("The update zip is empty.")
    if not any(parts == (MACOS_BUNDLE_NAME, "Contents", "Info.plist") for parts, *_ in entries):
        raise MacUpdateError("The update is missing Contents/Info.plist.")
    # A symlink can't be the parent of another entry; otherwise writing that entry
    # would follow the link outside the staging folder.
    link_prefixes = {parts for parts, _target in symlinks}
    for parts, *_ in entries:
        for index in range(1, len(parts)):
            if parts[:index] in link_prefixes:
                raise MacUpdateError("The update nests files beneath a symbolic link.")
    return zf, entries, symlinks


def extract_app_zip(archive: Path, destination: Path) -> Path:
    """Extract a validated update zip into destination and return the app bundle."""
    destination = Path(destination)
    destination.mkdir(parents=True, exist_ok=True)
    try:
        zf, entries, symlinks = _inspect_archive(Path(archive))
    except (OSError, ValueError, zipfile.BadZipFile, UnicodeDecodeError) as exc:
        raise MacUpdateError(f"The downloaded update isn't a valid update zip: {exc}") from exc
    written_total = 0
    try:
        for parts, info, kind, _target in entries:
            target = destination.joinpath(*parts)
            if kind == "dir":
                target.mkdir(parents=True, exist_ok=True)
                continue
            if kind == "link":
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            if target.is_symlink():
                raise MacUpdateError("The update contains conflicting symlinks.")
            mode = (info.external_attr >> 16) & 0o777
            written = 0
            with zf.open(info, "r") as source, target.open("wb") as output:
                while True:
                    chunk = source.read(1024 * 1024)
                    if not chunk:
                        break
                    written += len(chunk)
                    written_total += len(chunk)
                    if written > MAX_EXTRACTED_BYTES or written_total > MAX_EXTRACTED_BYTES:
                        raise MacUpdateError("The update expands to an unexpectedly large size.")
                    output.write(chunk)
            os.chmod(target, mode or 0o644)
        # Links come last so no regular file is ever written through one.
        for parts, target_text in symlinks:
            target = destination.joinpath(*parts)
            if target.exists() or target.is_symlink():
                raise MacUpdateError(f"The update contains duplicate paths: {'/'.join(parts)}")
            target.parent.mkdir(parents=True, exist_ok=True)
            os.symlink(target_text, target)
    except (OSError, zipfile.BadZipFile) as exc:
        raise MacUpdateError(f"The update couldn't be extracted: {exc}") from exc
    finally:
        zf.close()
    app = destination / MACOS_BUNDLE_NAME
    verify_app_bundle(app, check_signature=False)
    return app


def _new_backup_path(current_app: Path) -> Path:
    stamp = time.strftime("%Y%m%d-%H%M%S")
    return current_app.parent / f".{current_app.name}.update-backup-{stamp}-{os.getpid()}"


def _rename(source: Path, target: Path) -> None:
    try:
        os.replace(source, target)
    except OSError as exc:
        raise MacUpdateError(f"The update couldn't move {source.name}: {exc}") from exc


def install_app_bundle(current_app: Path, new_app: Path, launch=None):
    """Atomically swap new_app into current_app's path, clear quarantine and launch it.

    Returns the backup path. The caller should leave it alone until a later launch,
    because the old process may still have files mapped from it.
    """
    current_app = Path(current_app).absolute()
    new_app = Path(new_app).absolute()
    launch = launch or launch_app
    parent = current_app.parent
    if not current_app.is_dir() or current_app.is_symlink():
        raise MacUpdateError("The running app bundle couldn't be found for replacement.")
    if not parent.is_dir():
        raise MacUpdateError("The folder containing the app doesn't exist anymore.")
    if not os.access(parent, os.W_OK):
        raise MacUpdateError(
            "Crit Launcher can't replace itself in this folder. Move it to ~/Applications "
            "or another folder you own, then try again.")
    try:
        if new_app.stat().st_dev != parent.stat().st_dev:
            raise MacUpdateError("The update must be staged on the same disk as the app.")
    except OSError as exc:
        raise MacUpdateError(f"The downloaded update is unavailable: {exc}") from exc
    verify_app_bundle(new_app, check_signature=False)
    backup = _new_backup_path(current_app)
    if backup.exists():
        raise MacUpdateError("An update backup already exists; try again in a moment.")
    _rename(current_app, backup)
    try:
        os.utime(backup, None)
    except OSError:
        pass
    try:
        _rename(new_app, current_app)
    except MacUpdateError:
        _rename(backup, current_app)
        raise
    try:
        clear_quarantine(current_app)
        launch(current_app)
    except Exception as exc:
        rollback_error = None
        try:
            # Put the failed bundle back where it was staged, then restore the old one.
            if current_app.exists():
                os.replace(current_app, new_app)
            os.replace(backup, current_app)
        except OSError as rollback_exc:
            rollback_error = rollback_exc
        if rollback_error is not None:
            raise MacUpdateError(
                f"The update failed and the previous app couldn't be restored. Its backup is at "
                f"{backup}. Original error: {exc}") from exc
        # The old process is still running from this app; it must not launch a
        # second copy of the restored bundle.
        raise MacUpdateError(f"The update couldn't be started, so the previous app was restored: {exc}") from exc
    return backup


def launch_app(app: Path) -> None:
    try:
        result = subprocess.run(
            ["/usr/bin/open", "-n", str(app)], capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise MacUpdateError(f"macOS couldn't launch the updated app: {exc}") from exc
    if result.returncode != 0:
        detail = (result.stderr or result.stdout or "").strip()
        raise MacUpdateError(f"macOS couldn't launch the updated app: {detail}")


def cleanup_stale_backups(app: Path, max_age_seconds: int = 24 * 60 * 60) -> None:
    """Remove old, hidden update backups once no process should still need them."""
    app = Path(app)
    parent = app.parent
    cutoff = time.time() - max_age_seconds
    try:
        candidates = list(parent.glob(f".{app.name}.update-backup-*"))
    except OSError:
        return
    for candidate in candidates:
        try:
            if candidate.is_dir() and not candidate.is_symlink() and candidate.stat().st_mtime < cutoff:
                shutil.rmtree(candidate, ignore_errors=True)
        except OSError:
            continue
