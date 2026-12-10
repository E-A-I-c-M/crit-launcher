"""JS-bridge API: changelog and the signed macOS release mirror."""

import json
import time
import urllib.error

from ..config.paths import IS_OSX
from ..core.http import http_get_json, http_get_text
from ..core.logs import log_exception
from .changelog import (
    CHANGELOG_CACHE,
    CHANGELOG_REPO,
    MACOS_RELEASE_REPO,
    _CHANGELOG_SOURCE,
    _changelog_mem,
)
from .constants import MACOS_UPDATE_ASSET


class ChangelogApi:
    """Release notes."""

    @staticmethod
    def _mac_release(tag):
        """This fork's release for an upstream tag, if its macOS build is published."""
        if not IS_OSX:
            return None, []
        try:
            rel = http_get_json(
                f"https://api.github.com/repos/{MACOS_RELEASE_REPO}/releases?per_page=30",
                timeout=15, retries=1)
        except Exception:
            log_exception("macOS release mirror")
            return None, []
        releases = rel if isinstance(rel, list) else []
        wanted = {f"{tag}-mac", tag}
        for release in releases:
            if release.get("tag_name") in wanted and not release.get("draft"):
                return release, release.get("assets") or []
        return None, []

    def get_changelog(self, force=False):
        try:
            now = time.time()
            cached = _changelog_mem.get("value")
            if (not force and cached and _changelog_mem.get("source") == _CHANGELOG_SOURCE
                    and now - _changelog_mem.get("at", 0) < 600):
                return {"success": True, **cached}
            rel = http_get_json(f"https://api.github.com/repos/{CHANGELOG_REPO}/releases/latest",
                                timeout=15, retries=1)
            tag = rel.get("tag_name")
            asset = next((a for a in rel.get("assets", [])
                          if (a.get("name") or "").lower() == "changelog.txt"), None)
            text = None
            if asset and asset.get("browser_download_url"):
                try:
                    text = http_get_text(asset["browser_download_url"]).strip()
                except Exception:
                    log_exception("changelog.txt download")
            if not text:
                text = (rel.get("body") or "").strip()
            if not text:
                text = "No changelog was published with this release."
            assets = rel.get("assets", [])
            setup = next((a for a in assets if (a.get("name") or "").lower() == "setup.exe"), None) or next(
                (a for a in assets if (a.get("name") or "").lower().endswith(".exe")
                 and "setup" in (a.get("name") or "").lower()), None)
            mac_release, mac_assets = self._mac_release(tag)
            mac = next((a for a in mac_assets
                        if (a.get("name") or "") == MACOS_UPDATE_ASSET), None)
            mac_tag = mac_release.get("tag_name") if mac_release else None
            value = {"tag": tag, "name": rel.get("name"),
                     "date": rel.get("published_at"), "text": text[:20000],
                     "setup_url": setup.get("browser_download_url") if setup else None,
                     "setup_size": int(setup.get("size") or 0) if setup else 0,
                     "mac_url": mac.get("browser_download_url") if mac else None,
                     "mac_size": int(mac.get("size") or 0) if mac else 0,
                     "mac_tag": mac_tag, "mac_assets": mac_assets,
                     "assets": assets, "release_tag": tag}
            _changelog_mem["at"], _changelog_mem["value"] = now, value
            _changelog_mem["source"] = _CHANGELOG_SOURCE
            try:
                CHANGELOG_CACHE.write_text(json.dumps(value), encoding="utf-8")
            except OSError:
                pass
            return {"success": True, **value}
        except urllib.error.HTTPError as exc:
            if exc.code == 404:
                return {"success": False, "error": "No releases have been published yet."}
            log_exception("get_changelog")
        except Exception:
            log_exception("get_changelog")
        try:
            cached = json.loads(CHANGELOG_CACHE.read_text(encoding="utf-8"))
            return {"success": True, "cached": True, **cached}
        except Exception:
            return {"success": False, "error": "Couldn't load the changelog. Check your connection."}
