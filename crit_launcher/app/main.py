"""Program entry: builds the window and wires events."""

import logging
import os
import sys
import threading
import time

from ..bootstrap import init as init_environment
from ..config.paths import IS_LINUX, IS_OSX, RESOURCE_DIR
from ..config.settings import launcher_window_geometry, settings_store
from ..core.logs import log_exception
from ..ui.page import prepare_page, start_asset_download
from ..ui.webview_lifecycle import cancel_edge_scripts_on_close
from .facade import API


def _packaged_release_tag():
    """The full tag stamped into Info.plist, or None when running from source."""
    import plistlib
    from pathlib import Path

    if sys.platform != "darwin" or not getattr(sys, "frozen", False):
        return None
    executable = Path(sys.executable).resolve()
    bundle = next((p for p in executable.parents if p.suffix.lower() == ".app"), None)
    if bundle is None:
        return None
    try:
        with (bundle / "Contents" / "Info.plist").open("rb") as handle:
            info = plistlib.load(handle)
    except (OSError, ValueError, plistlib.InvalidFileException):
        return None
    tag = str(info.get("CritLauncherReleaseTag") or "").strip()
    return tag or None


def _check_macos_build() -> int:
    """CI smoke test for the frozen app; never opens a window.

    It checks that the Cocoa backend and bundled page/assets made it into the
    app, and that HTTPS works with the packaged certificate setup.
    """
    failures = []
    try:
        import webview  # noqa: F401
        import webview.platforms.cocoa  # noqa: F401

        logging.info("macOS build check: Cocoa webview backend imported")
    except Exception:
        logging.exception("macOS build check: Cocoa webview backend")
        failures.append("Cocoa webview backend")
    for rel in ("index.html", "assets/dark_Bg.png", "assets/mc/minecraft.png"):
        if not (RESOURCE_DIR / rel).is_file():
            logging.error("macOS build check: missing resource %s", rel)
            failures.append(f"resource {rel}")
    if getattr(sys, "frozen", False):
        from ..updates import macos as macos_update

        bundle = macos_update.current_app_bundle()
        if bundle is None:
            logging.error("macOS build check: couldn't locate the app bundle")
            failures.append("app bundle")
        else:
            logging.info("macOS build check: app bundle %s", bundle)
    try:
        import urllib.error

        from ..core.http import http_get_json
        from ..updates.changelog import CHANGELOG_REPO
        from ..version import APP_VERSION

        try:
            release = http_get_json(
                f"https://api.github.com/repos/{CHANGELOG_REPO}/releases/latest",
                timeout=20, retries=2)
            logging.info("macOS build check: version %s, latest release %s",
                         APP_VERSION, release.get("tag_name"))
        except urllib.error.HTTPError as exc:
            # A shared runner can hit GitHub's anonymous rate limit. TLS still worked,
            # which is what this smoke test is for; the release itself is published by
            # an authenticated gh command.
            if exc.code not in (403, 404, 429):
                raise
            logging.info("macOS build check: GitHub returned HTTP %s; TLS HTTPS works", exc.code)
    except Exception:
        logging.exception("macOS build check: HTTPS")
        failures.append("HTTPS")
    if failures:
        logging.error("macOS build check failed: %s", ", ".join(failures))
        return 1
    logging.info("macOS build check passed")
    return 0


def main():
    if sys.argv[1:] == ["--version"]:
        from ..version import APP_VERSION

        print(_packaged_release_tag() or f"v{APP_VERSION}")
        return 0
    init_environment()
    if sys.argv[1:] == ["--check-macos-build"]:
        return _check_macos_build()
    if IS_OSX:
        from ..updates import macos as macos_update

        app = macos_update.current_app_bundle()
        if app is not None:
            macos_update.cleanup_stale_backups(app)
    if len(sys.argv) >= 3 and sys.argv[1] == "--launch-instance":
        instance_name = " ".join(sys.argv[2:])
        api = API()
        result = api.launch(instance_name)
        if not result.get("success"):
            logging.error("Shortcut launch failed for %s: %s", instance_name, result.get("error"))
            return 1
        while True:
            with api._proc_lock:
                installing = instance_name in api._installing
            if not installing:
                break
            time.sleep(0.25)
        return 0

    if IS_LINUX:
        # Use the Qt (QtWebEngine) backend. It ships inside the AppImage; GTK/WebKit would not.
        os.environ.setdefault("QT_API", "pyqt6")
    import webview

    start_asset_download()
    api = API()
    index_path = prepare_page()

    try:
        win_w, win_h, min_w, min_h = launcher_window_geometry(settings_store.read())
    except Exception:
        log_exception("read window size")
        win_w, win_h, min_w, min_h = 1080, 700, 900, 580

    window = webview.create_window(
        "Crit Launcher",
        str(index_path),
        js_api=api,
        width=win_w,
        height=win_h,
        min_size=(min_w, min_h),
        resizable=True,
        background_color="#0b0c0e",
    )
    api.set_window(window)
    # pywebview runs `closing` on the GUI thread. Don't wait for servers or
    # evaluate JavaScript from there; let the native window close first.
    window.events.closing += api._begin_close
    if sys.platform == "win32":
        window.events.before_show += cancel_edge_scripts_on_close

    def on_closed():
        api.cancel_minecraft_web_login()

    window.events.closed += on_closed
    api._presence_sync()

    def on_shown():
        api.apply_saved_titlebar_theme()

    try:
        window.events.shown += on_shown
    except Exception:
        log_exception("hook shown event")

    # macOS uses pywebview's native Cocoa/WKWebView backend; Linux ships Qt.
    try:
        webview.start(gui="cocoa" if IS_OSX else ("qt" if IS_LINUX else None), debug=False)
    finally:
        api._begin_close()
        # Discord IPC can be blocked on a read, so don't hold up exit on it.
        threading.Thread(target=api._presence_sync_off, daemon=True).start()
        for name, cleanup in (("e4mc", api.stop_e4mc), ("servers", api.stop_all_servers)):
            try:
                cleanup()
            except Exception:
                log_exception(f"stop {name} on close")
