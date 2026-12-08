"""Libraries and assets: resolving, downloading and extracting natives."""

import re
import shutil
import time
import zipfile
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import as_completed
from pathlib import Path

from ..core.fsutil import file_is_valid, is_within
from ..core.http import http_download
from ..core.logs import log_exception
from ..core.system import current_arch, current_os_name
from .constants import LIBRARIES_BASE_URL
from .rules import rules_allow


def maven_to_path(name: str) -> str:
    parts = name.split(":")
    group, artifact, version = parts[0], parts[1], parts[2]
    classifier = parts[3] if len(parts) > 3 else None
    ext = "jar"
    if "@" in version:
        version, ext = version.split("@", 1)
    if classifier and "@" in classifier:
        classifier, ext = classifier.split("@", 1)
    group_path = group.replace(".", "/")
    filename = f"{artifact}-{version}"
    if classifier:
        filename += f"-{classifier}"
    filename += f".{ext}"
    return f"{group_path}/{artifact}/{version}/{filename}"


def lib_key(name: str) -> str:
    parts = name.split(":")
    if len(parts) < 3:
        return name
    key = f"{parts[0]}:{parts[1]}"
    if len(parts) > 3:
        key += ":" + parts[3].split("@", 1)[0]
    return key


def fix_maven_url(url: str) -> str:
    url = url.replace("http://files.minecraftforge.net/maven/", "https://maven.minecraftforge.net/")
    if url.startswith("http://") and not url.startswith(("http://127.0.0.1", "http://localhost")):
        url = "https://" + url[len("http://"):]
    if not url.endswith("/"):
        url += "/"
    return url


def _classifier(name: str) -> str:
    parts = name.split(":")
    return parts[3].split("@", 1)[0].lower() if len(parts) > 3 else ""


def _macos_arm64_host() -> bool:
    return current_os_name() == "osx" and current_arch() == "arm64"


def _arm64_macos_native_artifacts(libraries: list, features: dict) -> set:
    """``group:artifact`` pairs that ship an arm64 macOS natives jar in this version."""
    keys = set()
    for lib in libraries:
        if lib.get("clientreq") is False:
            continue
        if "rules" in lib and not rules_allow(lib["rules"], features):
            continue
        name = lib.get("name", "")
        if _classifier(name) == "natives-macos-arm64":
            parts = name.split(":")
            keys.add((parts[0], parts[1]))
    return keys


def collect_library_entries(libraries: list, features=None, dedupe: bool = True):
    classpath_entries = []
    native_entries = []
    features = features or {}
    seen_keys = set()
    seen_native_paths = set()

    # Apple Silicon can't load Intel dylibs, and Mojang lists both macOS native jars for
    # 1.19+ (natives-macos and natives-macos-arm64) with an OS-only rule. Fetch and launch
    # only the arm64 one there; Windows and Linux keep every artifact Mojang lists.
    arm64_only = _macos_arm64_host()
    arm64_natives = _arm64_macos_native_artifacts(libraries, features) if arm64_only else set()

    def _skip_intel_macos_natives(name: str) -> bool:
        if not arm64_only or _classifier(name) != "natives-macos":
            return False
        parts = name.split(":")
        return len(parts) > 1 and (parts[0], parts[1]) in arm64_natives

    def _key(name: str, path: str) -> str:
        # Launch classpaths only need one jar per group:artifact, but installer
        # processors can depend on several versions of the same artifact
        # (e.g. srgutils 0.6.2 and 0.6.6), so keep the full coordinate there.
        if not dedupe:
            return name or path
        return lib_key(name) if name else path

    for lib in libraries:
        if lib.get("clientreq") is False:
            continue
        if "rules" in lib and not rules_allow(lib["rules"], features):
            continue

        name = lib.get("name", "")
        if _skip_intel_macos_natives(name):
            continue
        downloads = lib.get("downloads") or {}
        artifact = downloads.get("artifact")

        if artifact and artifact.get("path"):
            key = _key(name, artifact["path"])
            if key not in seen_keys:
                seen_keys.add(key)
                classpath_entries.append({
                    "path": artifact["path"],
                    "url": artifact.get("url", ""),
                    "size": artifact.get("size"),
                    "sha1": artifact.get("sha1"),
                })
        elif name and not downloads.get("classifiers"):
            key = _key(name, "")
            if key not in seen_keys:
                seen_keys.add(key)
                path = maven_to_path(name)
                base_url = fix_maven_url(lib.get("url") or LIBRARIES_BASE_URL)
                classpath_entries.append({
                    "path": path,
                    "url": base_url + path,
                    "size": lib.get("size"),
                    "sha1": lib.get("sha1"),
                })

        natives_map = lib.get("natives")
        if natives_map:
            classifier_key = natives_map.get(current_os_name())
            if classifier_key:
                classifiers = downloads.get("classifiers", {})
                if (arm64_only and "macos" in classifier_key.lower()
                        and "arm64" not in classifier_key.lower()
                        and classifier_key + "-arm64" in classifiers):
                    # Older metadata that predates ${arch}: the arm64 dylibs are the usable ones.
                    classifier_key += "-arm64"
                classifier_key = classifier_key.replace("${arch}", current_arch())
                native_artifact = classifiers.get(classifier_key)
                if native_artifact and native_artifact.get("path"):
                    if native_artifact["path"] in seen_native_paths:
                        continue
                    seen_native_paths.add(native_artifact["path"])
                    exclude = lib.get("extract", {}).get("exclude", [])
                    native_entries.append({
                        "path": native_artifact["path"],
                        "url": native_artifact.get("url", ""),
                        "size": native_artifact.get("size"),
                        "sha1": native_artifact.get("sha1"),
                        "extract_exclude": exclude,
                    })

    return classpath_entries, native_entries


def entry_weight(entry: dict) -> int:
    return int(entry.get("size") or 300_000)


def ensure_file(entry: dict, dest_root: Path, tracker, retries: int = 3):
    dest = dest_root / entry["path"]
    quick_sha = None if entry.get("quick") else entry.get("sha1")
    if file_is_valid(dest, entry.get("size"), quick_sha):
        return dest
    if not entry.get("url"):
        raise RuntimeError(f"Failed to download library: {entry['path']} (no URL)")

    def cb(n):
        if tracker:
            tracker.add(n)

    last = None
    for attempt in range(retries):
        try:
            http_download(entry["url"], dest, entry.get("size"), entry.get("sha1"), cb)
            return dest
        except Exception as exc:
            last = exc
            time.sleep(1.0 * (attempt + 1))
    raise RuntimeError(f"Failed to download {entry['path']} ({last})") from last


def download_all(items, tracker, workers: int = 10):
    todo, missing, seen = [], [], set()
    for entry, root in items:
        dest = root / entry["path"]
        key = str(dest)
        if key in seen:
            continue
        seen.add(key)
        quick_sha = None if entry.get("quick") else entry.get("sha1")
        if file_is_valid(dest, entry.get("size"), quick_sha):
            tracker.add(entry_weight(entry))
            continue
        if not entry.get("url"):
            missing.append(entry)
            continue
        todo.append((entry, root))

    if not todo:
        return missing
    if len(todo) == 1 or workers <= 1:
        for entry, root in todo:
            ensure_file(entry, root, tracker)
        return missing

    with ThreadPoolExecutor(max_workers=min(workers, len(todo))) as pool:
        futures = [pool.submit(ensure_file, e, r, tracker) for e, r in todo]
        try:
            for fut in as_completed(futures):
                fut.result()
        except Exception:
            for fut in futures:
                fut.cancel()
            raise
    return missing


def extract_natives(native_paths_and_excludes, natives_dir: Path):
    shutil.rmtree(natives_dir, ignore_errors=True)
    natives_dir.mkdir(parents=True, exist_ok=True)
    for jar_path, exclude in native_paths_and_excludes:
        try:
            with zipfile.ZipFile(jar_path, "r") as zf:
                for member in zf.namelist():
                    if member.startswith("META-INF/") or member.endswith("/"):
                        continue
                    if any(member.startswith(ex.rstrip("/") + "/") or member == ex
                           for ex in exclude):
                        continue
                    if not is_within(natives_dir, natives_dir / member):
                        continue
                    zf.extract(member, natives_dir)
        except zipfile.BadZipFile:
            log_exception(f"Bad native jar: {jar_path}")


def _jar_main_class(jar_path: Path) -> str | None:
    try:
        with zipfile.ZipFile(jar_path) as zf:
            manifest = zf.read("META-INF/MANIFEST.MF").decode("utf-8", "ignore")
            manifest = manifest.replace("\r\n ", "").replace("\n ", "")
            m = re.search(r"Main-Class:\s*(\S+)", manifest)
            if m:
                return m.group(1)
    except Exception:
        pass
    return None
