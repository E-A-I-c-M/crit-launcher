"""JS-bridge API: self-update."""

import logging
import os
import posixpath
import shutil
import sys
import tempfile
import threading
import time
from pathlib import Path
from urllib.parse import urlparse

from ..config.paths import DATA_DIR, IS_LINUX, IS_OSX
from ..config.settings import settings_store
from ..core.http import http_download
from ..core.logs import log_exception
from ..version import APP_VERSION
from . import macos as macos_update
from .changelog import CHANGELOG_REPO, _version_tuple
from .constants import MACOS_UPDATE_ASSET
from .signature import MACOS_UPDATE_TRUSTED_KEYS, update_signed_sha256


class UpdatesApi:
    """Launcher self-update."""

    def _installer_for(self, result: dict) -> bool:
        if IS_OSX:
            return bool(result.get("mac_url")) and bool(
                getattr(sys, "frozen", False) and macos_update.current_app_bundle())
        return bool(result.get("setup_url"))

    def check_for_updates(self, force=False):
        try:
            res = self.get_changelog(bool(force))
            if not res.get("success"):
                return {"success": False, "error": res.get("error") or "Couldn't check for updates."}
            tag = res.get("tag") or ""
            muted = settings_store.read().get("update_muted_at") == APP_VERSION
            installer = self._installer_for(res)
            if IS_OSX:
                # The installable version is the fork's signed macOS build, not merely
                # the upstream tag: an upstream release with no mac asset isn't an update.
                mac_tag = res.get("mac_tag") or ""
                available = bool(res.get("mac_url")) and (
                    _version_tuple(mac_tag) > _version_tuple(APP_VERSION))
                latest = mac_tag or tag
            else:
                available = _version_tuple(tag) > _version_tuple(APP_VERSION)
                latest = tag
            return {"success": True, "current": APP_VERSION, "latest": latest,
                    "available": available, "installer": installer, "muted": muted}
        except Exception:
            log_exception("check_for_updates")
            return {"success": False, "error": "Couldn't check for updates."}

    def mute_updates(self):
        try:
            settings_store.update(lambda st: st.__setitem__("update_muted_at", APP_VERSION))
            return {"success": True}
        except Exception:
            log_exception("mute_updates")
            return {"success": False, "error": "Couldn't save that."}

    def install_update(self):
        if IS_LINUX:
            try:
                import webbrowser
                webbrowser.open(f"https://github.com/{CHANGELOG_REPO}/releases/latest")
            except Exception:
                log_exception("open releases page")
            return {"success": False,
                    "error": "Opened the releases page in your browser. Download the new AppImage there."}
        if IS_OSX:
            if not getattr(sys, "frozen", False):
                return {"success": False,
                        "error": "Automatic updates are available in the packaged macOS app. "
                                 f"Download it from https://github.com/{CHANGELOG_REPO}/releases/latest."}
            if not macos_update.current_app_bundle():
                return {"success": False, "error": "The updater couldn't locate the Crit Launcher app bundle."}
            if getattr(self, "_mac_update_running", False):
                return {"success": False, "error": "An update is already being installed."}
            self._mac_update_running = True
            threading.Thread(target=self._mac_update_worker, daemon=True).start()
            return {"success": True}
        if os.name != "nt":
            return {"success": False, "error": "Automatic updating isn't available on this platform."}
        threading.Thread(target=self._update_worker, daemon=True).start()
        return {"success": True}

    def _update_worker(self):
        try:
            res = self.get_changelog(True)
            url = res.get("setup_url") if res.get("success") else None
            if not url:
                self.emit("updateError", {"message": "The latest release has no setup.exe to install."})
                return
            size = int(res.get("setup_size") or 0)
            dest = DATA_DIR / "update" / "setup.exe"

            # A hijacked release is only dangerous because we run it, so the
            # signature has to be checked before anything reaches startfile.
            try:
                expected = update_signed_sha256(res, Path(url).name)
            except RuntimeError as exc:
                self.emit("updateError", {"message": str(exc)})
                return
            done = [0]

            def progress(n):
                done[0] += n
                if size:
                    self.emit("updateProgress", {"percent": min(100, int(done[0] * 100 / size))})

            self.emit("updateProgress", {"percent": 0})
            http_download(url, dest, size or None, expected, progress_cb=progress)
            self.emit("updateInstalling", {})
            os.startfile(str(dest))
            time.sleep(1.5)
            if self._window is not None:
                self._window.destroy()
        except Exception:
            log_exception("update")
            self.emit("updateError", {"message": "Couldn't download the update. Check your connection and try again."})

    def _mac_update_worker(self):
        staging = None
        installed = False
        try:
            res = self.get_changelog(True)
            if not res.get("success"):
                self.emit("updateError", {"message": res.get("error") or "Couldn't check for updates."})
                return
            url = res.get("mac_url")
            if not url:
                self.emit("updateError",
                          {"message": "The latest release has no macOS app to install."})
                return
            asset_name = posixpath.basename(urlparse(url).path)
            if asset_name != MACOS_UPDATE_ASSET:
                self.emit("updateError", {"message": "The latest release's macOS asset has an unexpected name."})
                return
            mac_assets = res.get("mac_assets") or []
            if not any(a.get("name") == MACOS_UPDATE_ASSET for a in mac_assets):
                self.emit("updateError", {"message": "The latest release's macOS asset is incomplete."})
                return
            mac_release = {"tag_name": res.get("mac_tag"), "assets": mac_assets}
            try:
                expected = update_signed_sha256(
                    mac_release, asset_name, trusted_keys=MACOS_UPDATE_TRUSTED_KEYS)
            except RuntimeError as exc:
                self.emit("updateError", {"message": str(exc)})
                return

            size = int(res.get("mac_size") or 0)
            dest = DATA_DIR / "update" / asset_name
            done = [0]

            def progress(n):
                done[0] += n
                if size:
                    self.emit("updateProgress", {"percent": min(100, int(done[0] * 100 / size))})

            self.emit("updateProgress", {"percent": 0})
            http_download(url, dest, size or None, expected, progress_cb=progress)
            current_app = macos_update.current_app_bundle()
            if current_app is None:
                self.emit("updateError", {"message": "The updater couldn't locate the Crit Launcher app bundle."})
                return
            if not os.access(current_app.parent, os.W_OK):
                self.emit("updateError", {
                    "message": "Crit Launcher can't replace itself in this folder. Move it to "
                               "~/Applications or another folder you own, then try again.",
                })
                return
            # Staging beside the app keeps the swap on one filesystem, which is
            # what makes renaming the old and new bundles atomic.
            staging = Path(tempfile.mkdtemp(
                prefix=f".{current_app.name}.update-", dir=str(current_app.parent)))
            self.emit("updateInstalling", {})
            new_app = macos_update.extract_app_zip(dest, staging)
            macos_update.verify_app_bundle(new_app)
            macos_update.clear_quarantine(new_app)
            backup = macos_update.install_app_bundle(current_app, new_app)
            installed = True
            logging.info("Installed update %s; previous app kept at %s",
                         res.get("mac_tag"), backup)
            self.emit("updateInstalling", {})
            time.sleep(1.5)
            if self._window is not None:
                self._window.destroy()
        except macos_update.MacUpdateError as exc:
            logging.error("macOS update failed: %s", exc)
            self.emit("updateError", {"message": str(exc)})
        except Exception:
            log_exception("macOS update")
            self.emit("updateError",
                      {"message": "Couldn't install the update. Check your connection and try again."})
        finally:
            self._mac_update_running = False
            if staging is not None:
                shutil.rmtree(staging, ignore_errors=True)
            if installed:
                try:
                    dest.unlink(missing_ok=True)
                except (NameError, OSError):
                    pass
