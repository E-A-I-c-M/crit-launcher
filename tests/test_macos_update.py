import os
import plistlib
import stat
import sys
import tempfile
import time
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

from crit_launcher.updates import api as updates_api
from crit_launcher.updates import api_changelog, macos, signature
from crit_launcher.updates.changelog import _version_tuple


def make_app(root: Path, marker: str, name: str = "CritLauncher.app") -> Path:
    app = Path(root) / name
    (app / "Contents" / "MacOS").mkdir(parents=True)
    (app / "Contents" / "Resources").mkdir(parents=True)
    executable = app / "Contents" / "MacOS" / "CritLauncher"
    executable.write_text(marker, encoding="utf-8")
    executable.chmod(0o755)
    with (app / "Contents" / "Info.plist").open("wb") as handle:
        plistlib.dump({"CFBundleExecutable": "CritLauncher",
                       "CFBundleIdentifier": "xyz.critlauncher.crit"}, handle)
    return app


def zip_app(app: Path, archive: Path) -> Path:
    with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED) as zf:
        for path in sorted(app.rglob("*")):
            zf.write(path, path.relative_to(app.parent).as_posix())
    return archive


class MacAppBundleTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def test_finds_the_running_app_bundle(self):
        app = make_app(self.root, "old")
        executable = app / "Contents" / "MacOS" / "CritLauncher"
        self.assertEqual(macos.current_app_bundle(executable), app.resolve())
        self.assertIsNone(macos.current_app_bundle(Path(self.root) / "crit.py"))

    def test_extracts_a_valid_bundle_and_keeps_the_executable_mode(self):
        app = make_app(self.root / "source", "new")
        archive = zip_app(app, self.root / "update.zip")
        extracted = macos.extract_app_zip(archive, self.root / "staging")
        self.assertEqual(extracted, self.root / "staging" / "CritLauncher.app")
        executable = extracted / "Contents" / "MacOS" / "CritLauncher"
        self.assertEqual(executable.read_text(encoding="utf-8"), "new")
        self.assertTrue(executable.stat().st_mode & stat.S_IXUSR)
        self.assertFalse((self.root / "staging" / "Other.app").exists())

    def test_rejects_unsafe_layouts(self):
        cases = {
            "escape.zip": [("CritLauncher.app/../../outside", b"x")],
            "other-top.zip": [("Other.app/Contents/Info.plist", b"x")],
            "missing-plist.zip": [("CritLauncher.app/Contents/MacOS/CritLauncher", b"x")],
        }
        for name, entries in cases.items():
            with self.subTest(name=name):
                archive = self.root / name
                with zipfile.ZipFile(archive, "w") as zf:
                    for entry, data in entries:
                        zf.writestr(entry, data)
                with self.assertRaises(macos.MacUpdateError):
                    macos.extract_app_zip(archive, self.root / f"out-{name}")

    def test_rejects_a_symlink_that_could_redirect_extraction(self):
        archive = self.root / "link.zip"
        with zipfile.ZipFile(archive, "w") as zf:
            info = zipfile.ZipInfo("CritLauncher.app/Contents/link")
            info.create_system = 3
            info.external_attr = (stat.S_IFLNK | 0o777) << 16
            zf.writestr(info, "../../../tmp")
        with self.assertRaises(macos.MacUpdateError):
            macos.extract_app_zip(archive, self.root / "out-link")

    def test_rejects_files_beneath_a_symlink(self):
        archive = self.root / "nested-link.zip"
        with zipfile.ZipFile(archive, "w") as zf:
            zf.writestr("CritLauncher.app/Contents/Info.plist", b"<plist/>")
            info = zipfile.ZipInfo("CritLauncher.app/Contents/link")
            info.create_system = 3
            info.external_attr = (stat.S_IFLNK | 0o777) << 16
            zf.writestr(info, ".")
            zf.writestr("CritLauncher.app/Contents/link/evil", b"x")
        with self.assertRaisesRegex(macos.MacUpdateError, "symbolic link"):
            macos.extract_app_zip(archive, self.root / "out-nested")

    def test_installs_the_new_bundle_and_keeps_a_backup(self):
        apps = self.root / "Applications"
        old = make_app(apps, "old")
        new = make_app(self.root / "staging", "new")
        launched = []

        def launch(app):
            launched.append(app)
            self.assertEqual((app / "Contents" / "MacOS" / "CritLauncher").read_text(), "new")

        with patch.object(macos, "clear_quarantine"):
            backup = macos.install_app_bundle(old, new, launch=launch)
        self.assertEqual(launched, [old])
        self.assertEqual((old / "Contents" / "MacOS" / "CritLauncher").read_text(), "new")
        self.assertEqual((backup / "Contents" / "MacOS" / "CritLauncher").read_text(), "old")
        self.assertTrue(backup.name.startswith(".CritLauncher.app.update-backup-"))

    def test_restores_the_previous_app_when_launching_fails(self):
        apps = self.root / "Applications"
        old = make_app(apps, "old")
        new = make_app(self.root / "staging", "new")

        def launch(_app):
            raise RuntimeError("open failed")

        with patch.object(macos, "clear_quarantine"), \
                self.assertRaisesRegex(macos.MacUpdateError, "previous app was restored"):
            macos.install_app_bundle(old, new, launch=launch)
        self.assertEqual((old / "Contents" / "MacOS" / "CritLauncher").read_text(), "old")
        self.assertEqual((new / "Contents" / "MacOS" / "CritLauncher").read_text(), "new")
        self.assertFalse(list(apps.glob(".CritLauncher.app.update-backup-*")))

    def test_removes_only_old_backups(self):
        apps = self.root / "Applications"
        app = make_app(apps, "current")
        old_backup = apps / ".CritLauncher.app.update-backup-old"
        fresh_backup = apps / ".CritLauncher.app.update-backup-new"
        old_backup.mkdir()
        fresh_backup.mkdir()
        past = time.time() - 3 * 24 * 60 * 60
        os.utime(old_backup, (past, past))
        macos.cleanup_stale_backups(app)
        self.assertFalse(old_backup.exists())
        self.assertTrue(fresh_backup.exists())


class MacUpdateSignatureTests(unittest.TestCase):
    def test_macos_manifest_uses_the_macos_key(self):
        release = {"tag_name": "v1.0.0-mac", "assets": [
            {"name": signature.UPDATE_SUMS, "browser_download_url": "https://example.test/SHA256SUMS"},
            {"name": signature.UPDATE_SIG, "browser_download_url": "https://example.test/SHA256SUMS.sig"},
            {"name": "CritLauncher-macOS-arm64.zip",
             "browser_download_url": "https://example.test/CritLauncher-macOS-arm64.zip"},
        ]}
        with patch.object(signature, "http_get_bytes", return_value=b"sums"), \
                patch.object(signature, "signed_asset_sha256", return_value="abc") as verify:
            signature.update_signed_sha256(release, "CritLauncher-macOS-arm64.zip")
        self.assertEqual(verify.call_args.kwargs["trusted_keys"],
                         signature.MACOS_UPDATE_TRUSTED_KEYS)

    def test_windows_assets_still_use_the_upstream_key(self):
        release = {"tag_name": "v1-test", "assets": [
            {"name": signature.UPDATE_SUMS, "browser_download_url": "https://example.test/SHA256SUMS"},
            {"name": signature.UPDATE_SIG, "browser_download_url": "https://example.test/SHA256SUMS.sig"},
            {"name": "setup.exe", "browser_download_url": "https://example.test/setup.exe"},
        ]}
        with patch.object(signature, "http_get_bytes", return_value=b"sums"), \
                patch.object(signature, "signed_asset_sha256", return_value="abc") as verify:
            signature.update_signed_sha256(release, "setup.exe")
        self.assertEqual(verify.call_args.kwargs["trusted_keys"],
                         signature.UPDATE_TRUSTED_KEYS)


class VersionTests(unittest.TestCase):
    def test_mac_release_tags_compare_numerically(self):
        self.assertGreater(_version_tuple("v1.0.1-mac"), _version_tuple("1.0.0-mac"))
        self.assertGreater(_version_tuple("v1.1.0-mac"), _version_tuple("1.0.9-mac"))
        self.assertEqual(_version_tuple("v1.0.0-mac"), _version_tuple("1.0.0"))

    def test_newer_release_without_a_mac_asset_is_not_offered(self):
        api = updates_api.UpdatesApi()
        with patch.object(api, "get_changelog", create=True,
                          return_value={"success": True, "tag": "v1.0.1-mac", "mac_url": None}), \
                patch.object(updates_api, "IS_OSX", True):
            result = api.check_for_updates()
        self.assertFalse(result["available"])
        self.assertFalse(result["installer"])

    def test_newer_mac_release_is_offered(self):
        api = updates_api.UpdatesApi()
        with patch.object(api, "get_changelog", create=True,
                          return_value={"success": True, "tag": "v1.10",
                                        "mac_tag": "v1.10-mac",
                                        "mac_url": "https://example.test/app.zip"}), \
                patch.object(updates_api, "IS_OSX", True), \
                patch.object(macos, "current_app_bundle", return_value=Path("/tmp/CritLauncher.app")), \
                patch.object(updates_api.sys, "frozen", True, create=True):
            result = api.check_for_updates()
        self.assertTrue(result["available"])
        self.assertTrue(result["installer"])
        self.assertEqual(result["latest"], "v1.10-mac")

    def test_upstream_version_without_a_new_mac_build_is_not_offered(self):
        api = updates_api.UpdatesApi()
        with patch.object(api, "get_changelog", create=True,
                          return_value={"success": True, "tag": "v1.9",
                                        "mac_tag": "v1.0.0-mac",
                                        "mac_url": "https://example.test/old.zip"}), \
                patch.object(updates_api, "IS_OSX", True):
            result = api.check_for_updates()
        self.assertFalse(result["available"])


class MacChangelogTests(unittest.TestCase):
    def test_release_exposes_the_macos_mirror_asset(self):
        upstream = {"tag_name": "v1.9", "name": "Test", "published_at": "2026-01-01T00:00:00Z",
                    "body": "notes", "assets": [{"name": "setup.exe", "size": 1,
                                                  "browser_download_url": "https://example.test/setup.exe"}]}
        mirror = {"tag_name": "v1.9-mac", "draft": False, "assets": [
            {"name": "CritLauncher-macOS-arm64.zip", "size": 123,
             "browser_download_url": "https://example.test/app.zip", "url": "https://api.test/1"}]}
        with tempfile.TemporaryDirectory() as tmp, \
                patch.object(api_changelog, "http_get_json", side_effect=[upstream, [mirror]]), \
                patch.object(api_changelog, "CHANGELOG_CACHE", Path(tmp) / "cache.json"), \
                patch.object(api_changelog, "_changelog_mem", {}):
            result = api_changelog.ChangelogApi().get_changelog(force=True)
        self.assertEqual(result["tag"], "v1.9")
        self.assertEqual(result["mac_tag"], "v1.9-mac")
        self.assertEqual(result["mac_url"], "https://example.test/app.zip")
        self.assertEqual(result["mac_size"], 123)

    def test_upstream_release_without_a_mac_mirror_has_no_mac_asset(self):
        upstream = {"tag_name": "v1.9", "name": "Test", "body": "notes", "assets": []}
        with tempfile.TemporaryDirectory() as tmp, \
                patch.object(api_changelog, "http_get_json", side_effect=[upstream, []]), \
                patch.object(api_changelog, "CHANGELOG_CACHE", Path(tmp) / "cache.json"), \
                patch.object(api_changelog, "_changelog_mem", {}):
            result = api_changelog.ChangelogApi().get_changelog(force=True)
        self.assertEqual(result["tag"], "v1.9")
        self.assertIsNone(result["mac_tag"])
        self.assertIsNone(result["mac_url"])


class MacUpdateWorkerTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.app = make_app(self.root / "Applications", "old")
        self.new_app = make_app(self.root / "staging-source", "new")
        self.archive = zip_app(self.new_app, self.root / "CritLauncher-macOS-arm64.zip")
        self.events = []
        self.api = updates_api.UpdatesApi()
        self.api._window = None
        self.api.emit = lambda name, data=None: self.events.append((name, data))

    def _release(self, include_mac=True):
        assets = [{"name": signature.UPDATE_SUMS, "browser_download_url": "https://example.test/SHA256SUMS"},
                  {"name": signature.UPDATE_SIG, "browser_download_url": "https://example.test/SHA256SUMS.sig"}]
        if include_mac:
            assets.append({"name": "CritLauncher-macOS-arm64.zip",
                           "browser_download_url": "https://example.test/CritLauncher-macOS-arm64.zip"})
        return {"success": True, "tag": "v1.9", "mac_tag": "v1.9-mac",
                "mac_url": ("https://example.test/CritLauncher-macOS-arm64.zip" if include_mac else None),
                "mac_size": self.archive.stat().st_size, "mac_assets": assets,
                "assets": assets}

    def _run_worker(self):
        with patch.object(self.api, "get_changelog", return_value=self._release(), create=True), \
                patch.object(updates_api, "DATA_DIR", self.root / "data"), \
                patch.object(updates_api, "http_download") as download, \
                patch.object(updates_api, "update_signed_sha256", return_value="a" * 64), \
                patch.object(macos, "current_app_bundle", return_value=self.app), \
                patch.object(macos, "verify_app_bundle"), \
                patch.object(macos, "clear_quarantine"), \
                patch.object(macos, "install_app_bundle", return_value=self.root / "backup") as install, \
                patch.object(updates_api.time, "sleep"):
            download.side_effect = lambda _url, dest, *args, **kwargs: dest.parent.mkdir(
                parents=True, exist_ok=True) or dest.write_bytes(self.archive.read_bytes())
            self.api._mac_update_worker()
        return install

    def test_downloads_validates_and_installs_the_mac_asset(self):
        install = self._run_worker()
        self.assertEqual(install.call_count, 1)
        current, new = install.call_args.args
        self.assertEqual(current, self.app)
        self.assertEqual(new.name, "CritLauncher.app")
        self.assertFalse(new.exists())  # staging is removed after the worker
        self.assertIn(("updateInstalling", {}), self.events)
        self.assertFalse(any(name == "updateError" for name, _ in self.events))

    def test_reports_a_release_without_a_macos_asset(self):
        with patch.object(self.api, "get_changelog", return_value=self._release(include_mac=False), create=True):
            self.api._mac_update_worker()
        self.assertTrue(any(name == "updateError" for name, _ in self.events))

    def test_reports_a_bad_signature_without_downloading(self):
        with patch.object(self.api, "get_changelog", return_value=self._release(), create=True), \
                patch.object(updates_api, "http_download") as download, \
                patch.object(updates_api, "update_signed_sha256",
                             side_effect=RuntimeError("signature mismatch")):
            self.api._mac_update_worker()
        download.assert_not_called()
        self.assertTrue(any(name == "updateError" for name, _ in self.events))


if __name__ == "__main__":
    unittest.main()
