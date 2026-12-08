"""Regression tests for the macOS / Apple Silicon platform support.

Run from the project root:  python3 -m unittest discover -s tests

The macOS-only decisions (paths, java_home, Rosetta filtering, ARM64 natives, shortcuts)
are exercised by patching the platform probes, so this file also runs on Linux and Windows
and keeps guarding the Windows/Linux behaviour from those machines.
"""

import os
import shlex
import subprocess
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))



def _write_fake_java(path: Path):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    path.chmod(0o755)
    return path


class MacPathTests(unittest.TestCase):
    """The data/vanilla layout is chosen at import time, so those run in a fresh interpreter."""

    def _run_child(self, code: str, env_extra: dict):
        env = os.environ.copy()
        env.pop("CRIT_LAUNCHER_DATA", None)
        env.pop("XDG_DATA_HOME", None)
        env.update(env_extra)
        subprocess.run([sys.executable, "-c", textwrap.dedent(code)], cwd=ROOT, env=env, check=True)

    def test_frozen_macos_uses_user_dirs_and_standard_page(self):
        with tempfile.TemporaryDirectory(prefix="crit-macos-paths-") as tmp:
            root = Path(tmp)
            home = root / "home"
            resources = root / "bundle" / "Contents" / "Resources"
            executable = root / "Applications" / "Crit Launcher.app" / "Contents" / "MacOS" / "Crit Launcher"
            home.mkdir()
            resources.mkdir(parents=True)
            executable.parent.mkdir(parents=True)
            (resources / "index.html").write_text("standard page", encoding="utf-8")
            (resources / "index.linux.html").write_text("linux page", encoding="utf-8")

            self._run_child("""
                import os, sys
                from pathlib import Path

                os.name = "posix"       # simulate a POSIX host whatever the test machine is
                sys.platform = "darwin"
                sys.frozen = True
                sys.executable = os.environ["FAKE_EXECUTABLE"]
                sys._MEIPASS = os.environ["FAKE_RESOURCES"]

                from crit_launcher.config import paths
                from crit_launcher.ui.assets import UI_ASSETS_DIR
                from crit_launcher.ui.page import prepare_page

                home = Path.home()
                assert paths.IS_OSX and paths.IS_MACOS and not paths.IS_LINUX and not paths.IS_WINDOWS
                assert paths.DATA_DIR == home / "Library" / "Application Support" / "crit-launcher"
                assert paths.VANILLA_GAME_DIR == home / "Library" / "Application Support" / "minecraft"
                assert paths.VANILLA_RUNTIME_DIR == paths.VANILLA_GAME_DIR / "runtime"
                assert UI_ASSETS_DIR == paths.DATA_DIR / "ui_assets"
                assert paths.PAGE_DIR == paths.DATA_DIR / "web"
                assert paths.RESOURCE_DIR == Path(os.environ["FAKE_RESOURCES"])
                page = prepare_page()
                assert page == paths.PAGE_DIR / "index.html", page
                assert page.read_text(encoding="utf-8") == "standard page"
            """, {"HOME": str(home), "USERPROFILE": str(home),
                  "FAKE_EXECUTABLE": str(executable), "FAKE_RESOURCES": str(resources)})

    def test_macos_data_dirs_leave_mojangs_minecraft_folder_alone(self):
        with tempfile.TemporaryDirectory(prefix="crit-macos-dirs-") as tmp:
            home = Path(tmp) / "home"
            home.mkdir()
            self._run_child("""
                import os, sys
                from pathlib import Path

                os.name = "posix"
                sys.platform = "darwin"

                from crit_launcher.config import paths

                home = Path.home()
                assert not paths.VANILLA_GAME_DIR.exists()
                paths.ensure_data_dirs()
                assert paths.DATA_DIR.is_dir()
                assert (paths.DATA_DIR / "instances").is_dir()
                assert not paths.VANILLA_GAME_DIR.exists(), \\
                    "the launcher must not create or own Mojang's .minecraft folder"
            """, {"HOME": str(home), "USERPROFILE": str(home)})

    def test_custom_data_override_still_wins_on_macos(self):
        with tempfile.TemporaryDirectory(prefix="crit-macos-override-") as tmp:
            home = Path(tmp) / "home"
            override = Path(tmp) / "custom launcher data"
            home.mkdir()
            self._run_child("""
                import os, sys
                from pathlib import Path

                os.name = "posix"
                sys.platform = "darwin"

                from crit_launcher.config.paths import DATA_DIR, IS_OSX

                assert IS_OSX
                assert DATA_DIR == Path(os.environ["CRIT_LAUNCHER_DATA"])
            """, {"HOME": str(home), "USERPROFILE": str(home),
                  "CRIT_LAUNCHER_DATA": str(override)})

    def test_vanilla_dir_per_platform(self):
        from crit_launcher.config import paths

        home = Path("/fake-home")
        with patch.object(paths, "IS_WINDOWS", False), patch.object(paths, "IS_OSX", True), \
                patch.object(paths.Path, "home", classmethod(lambda cls: home)):
            self.assertEqual(paths._vanilla_game_dir(),
                             home / "Library" / "Application Support" / "minecraft")
        with patch.object(paths, "IS_WINDOWS", True), patch.object(paths, "IS_OSX", False), \
                patch.dict(os.environ, {"APPDATA": "/appdata"}, clear=False):
            self.assertEqual(paths._vanilla_game_dir(), Path("/appdata") / ".minecraft")
        with patch.object(paths, "IS_WINDOWS", False), patch.object(paths, "IS_OSX", False), \
                patch.object(paths.Path, "home", classmethod(lambda cls: home)):
            self.assertEqual(paths._vanilla_game_dir(), home / ".minecraft")


class VanillaDirCentralizationTests(unittest.TestCase):
    """Importers and Java discovery read one shared vanilla folder."""

    def test_minecraft_importer_reads_the_shared_vanilla_dir(self):
        from crit_launcher.importers import common as importers_common

        vanilla = Path("/sentinel/minecraft")
        with patch.object(importers_common, "VANILLA_GAME_DIR", vanilla):
            with patch.object(importers_common, "current_os_name", lambda: "osx"):
                self.assertEqual(importers_common._launcher_roots("minecraft"), [vanilla])
            with patch.object(importers_common, "current_os_name", lambda: "linux"):
                self.assertEqual(importers_common._launcher_roots("minecraft"), [vanilla])
            with patch.object(importers_common, "current_os_name", lambda: "windows"), \
                    patch.object(importers_common, "_windows_appdata", lambda: Path("/appdata")):
                self.assertEqual(importers_common._launcher_roots("minecraft"),
                                 [vanilla, Path("/appdata") / "minecraft"])

    def test_universal_importer_reads_the_shared_vanilla_dir(self):
        from crit_launcher.importers import universal

        vanilla = Path("/sentinel/minecraft")
        with patch.object(universal, "VANILLA_GAME_DIR", vanilla):
            for platform_name in ("osx", "linux", "windows"):
                with patch.object(universal, "current_os_name", lambda name=platform_name: name):
                    roots = dict(universal.universal_known_roots())
                    self.assertEqual(roots["Minecraft Launcher"], vanilla, platform_name)

    def test_java_discovery_scans_the_shared_vanilla_runtime_dir(self):
        from crit_launcher.minecraft import java

        with tempfile.TemporaryDirectory(prefix="crit-vanilla-runtime-") as tmp:
            root = Path(tmp)
            home = root / "home"
            home.mkdir()
            runtime = root / "minecraft" / "runtime"

            mac_java = _write_fake_java(
                runtime / "java-runtime-gamma" / "mac-os-arm64" / "java-runtime-gamma"
                / "jre.bundle" / "Contents" / "Home" / "bin" / "java")
            linux_java = _write_fake_java(
                runtime / "java-runtime-gamma" / "linux" / "java-runtime-gamma" / "bin" / "java")
            windows_java = _write_fake_java(
                runtime / "java-runtime-gamma" / "windows-x64" / "java-runtime-gamma" / "bin" / "java.exe")

            base = [
                patch.object(java, "VANILLA_RUNTIME_DIR", runtime),
                patch.object(java, "_java_home_jdks", lambda architecture=None: []),
                patch.object(java.shutil, "which", lambda exe: None),
                patch.object(java.Path, "home", classmethod(lambda cls: home)),
            ]
            for item in base:
                item.start()
            try:
                with patch.object(java, "current_os_name", lambda: "osx"):
                    self.assertIn(str(mac_java), java.find_system_javas())
                with patch.object(java, "current_os_name", lambda: "linux"):
                    self.assertIn(str(linux_java), java.find_system_javas())
                with patch.object(java, "current_os_name", lambda: "windows"):
                    self.assertIn(str(windows_java), java.find_system_javas())
            finally:
                for item in reversed(base):
                    item.stop()


class MacJavaDetectionTests(unittest.TestCase):

    def test_java_home_results_are_used_and_arm64_is_asked_for(self):
        from crit_launcher.minecraft import java

        calls = []

        def fake_run(argv, **kwargs):
            calls.append(list(argv))
            return SimpleNamespace(returncode=0,
                                   stdout="/Library/Java/JavaVirtualMachines/temurin-17.jdk/Contents/Home\n",
                                   stderr="")

        with patch.object(java, "current_os_name", lambda: "osx"), \
                patch.object(java.subprocess, "run", fake_run):
            homes = java._java_home_jdks("arm64")
        self.assertEqual(homes, ["/Library/Java/JavaVirtualMachines/temurin-17.jdk/Contents/Home"])
        self.assertEqual(calls, [[java.JAVA_HOME_TOOL, "-a", "arm64"]])

        with patch.object(java, "current_os_name", lambda: "windows"), \
                patch.object(java.subprocess, "run", fake_run):
            self.assertEqual(java._java_home_jdks("arm64"), [])

    def test_rosetta_java_and_apple_stubs_are_not_detected(self):
        from crit_launcher.minecraft import java

        with tempfile.TemporaryDirectory(prefix="crit-java-arch-") as tmp:
            root = Path(tmp)
            home = root / "home"
            jdks = home / "Library" / "Java" / "JavaVirtualMachines"
            native_java = _write_fake_java(jdks / "native.jdk" / "Contents" / "Home" / "bin" / "java")
            intel_java = _write_fake_java(jdks / "intel.jdk" / "Contents" / "Home" / "bin" / "java")

            def fake_arch(path):
                return {"x86_64"} if "intel.jdk" in str(path) else {"arm64"}

            with patch.object(java, "current_os_name", lambda: "osx"), \
                    patch.object(java, "current_arch", lambda: "arm64"), \
                    patch.object(java, "binary_arch", fake_arch), \
                    patch.object(java, "_java_home_jdks", lambda architecture=None: []), \
                    patch.object(java.shutil, "which", lambda exe: None), \
                    patch.object(java.Path, "home", classmethod(lambda cls: home)):
                found = java.find_system_javas()
            self.assertIn(str(native_java), found)
            self.assertNotIn(str(intel_java), found)

            with patch.object(java, "current_os_name", lambda: "osx"), \
                    patch.object(java, "current_arch", lambda: "64"), \
                    patch.object(java, "binary_arch", fake_arch), \
                    patch.object(java, "_java_home_jdks", lambda architecture=None: []), \
                    patch.object(java.shutil, "which", lambda exe: None), \
                    patch.object(java.Path, "home", classmethod(lambda cls: home)):
                intel_host = java.find_system_javas()
            self.assertIn(str(intel_java), intel_host)

        self.assertTrue(java._is_java_stub(
            Path("/System/Library/Java/JavaVirtualMachines/1.6.0.jdk/Contents/Home/bin/java")))
        self.assertTrue(java._is_java_stub(
            Path("/Library/Internet Plug-Ins/JavaAppletPlugin.plugin/Contents/Home/bin/java")))
        self.assertFalse(java._is_java_stub(Path("/Library/Java/JavaVirtualMachines/temurin-17.jdk")))

    def test_usr_bin_java_shim_is_ignored_on_apple_silicon(self):
        from crit_launcher.minecraft import java

        with tempfile.TemporaryDirectory(prefix="crit-java-shim-") as tmp:
            root = Path(tmp)
            home = root / "home"
            home.mkdir()
            shim = _write_fake_java(root / "usr" / "bin" / "java")

            with patch.object(java, "current_os_name", lambda: "osx"), \
                    patch.object(java, "current_arch", lambda: "arm64"), \
                    patch.object(java, "_is_macos_java_shim", lambda path: True), \
                    patch.object(java, "_java_home_jdks", lambda architecture=None: []), \
                    patch.object(java.shutil, "which", lambda exe: str(shim)), \
                    patch.object(java.Path, "home", classmethod(lambda cls: home)):
                found = java.find_system_javas()
            self.assertNotIn(str(shim), found)

        with patch.object(java, "current_os_name", lambda: "osx"), \
                patch.object(java.Path, "resolve", lambda self: Path("/usr/bin/java")):
            self.assertTrue(java._is_macos_java_shim("/usr/bin/java"))
        with patch.object(java, "current_os_name", lambda: "linux"):
            self.assertFalse(java._is_macos_java_shim("/usr/bin/java"))

    def test_current_arch_sees_arm64_even_under_rosetta(self):
        from crit_launcher.core import system

        with patch.object(system, "IS_OSX", True), \
                patch.object(system, "apple_silicon", lambda: True), \
                patch.object(system.platform, "machine", lambda: "x86_64"):
            self.assertEqual(system.current_arch(), "arm64")
        with patch.object(system, "IS_OSX", True), \
                patch.object(system, "apple_silicon", lambda: False), \
                patch.object(system.platform, "machine", lambda: "x86_64"):
            self.assertEqual(system.current_arch(), "64")
        with patch.object(system, "IS_OSX", False), \
                patch.object(system.platform, "machine", lambda: "aarch64"):
            self.assertEqual(system.current_arch(), "arm64")

    def test_binary_arch_reads_fat_mach_o(self):
        from crit_launcher.core import system

        with tempfile.TemporaryDirectory(prefix="crit-binary-arch-") as tmp:
            binary = Path(tmp) / "java"
            binary.write_bytes(b"\xcf\xfa\xed\xfe")
            with patch.object(system, "IS_OSX", True), \
                    patch.object(system.subprocess, "run",
                                 lambda argv, **kw: SimpleNamespace(returncode=0,
                                                                    stdout="x86_64 arm64\n",
                                                                    stderr="")):
                self.assertEqual(system.binary_arch(binary), {"x86_64", "arm64"})

    def test_managed_runtime_platform_matrix(self):
        from crit_launcher.minecraft import java

        cases = [
            ("osx", "arm64", "mac-os-arm64"),
            ("osx", "64", "mac-os"),
            ("windows", "64", "windows-x64"),
            ("windows", "arm64", "windows-arm64"),
            ("linux", "64", "linux"),
            ("linux", "32", "linux-i386"),
        ]
        for system, arch, expected in cases:
            with patch.object(java, "current_os_name", lambda name=system: name), \
                    patch.object(java, "current_arch", lambda value=arch: value):
                self.assertEqual(java.mojang_runtime_platform(), expected, (system, arch))

    def test_managed_runtime_java_is_found_in_the_bundle_layout(self):
        from crit_launcher.minecraft import java

        with tempfile.TemporaryDirectory(prefix="crit-managed-java-") as tmp:
            runtime = Path(tmp) / "runtime"
            component = runtime / "java-runtime-gamma"
            java_bin = _write_fake_java(component / "jre.bundle" / "Contents" / "Home" / "bin" / "java")
            (component / ".crit_installed").write_text("1", encoding="utf-8")
            with patch.object(java, "RUNTIME_DIR", runtime):
                self.assertEqual(java.managed_java_path("java-runtime-gamma"), str(java_bin))
                self.assertIsNone(java.managed_java_path("jre-legacy"))

    def test_apple_silicon_java_8_gap_is_explained(self):
        from crit_launcher.minecraft import java

        with patch.object(java, "mojang_runtime_platform", lambda: "mac-os-arm64"), \
                patch.object(java, "http_get_json", lambda *a, **kw: {"mac-os-arm64": {}}):
            with self.assertRaises(RuntimeError) as ctx:
                java.install_managed_java("jre-legacy", None)
        message = str(ctx.exception)
        self.assertIn("Apple Silicon", message)
        self.assertIn("Rosetta", message)
        self.assertIn("1.19", message)

        with patch.object(java, "mojang_runtime_platform", lambda: "linux"), \
                patch.object(java, "http_get_json", lambda *a, **kw: {"linux": {}}):
            with self.assertRaises(RuntimeError) as ctx:
                java.install_managed_java("jre-legacy", None)
        self.assertIn("jre-legacy", str(ctx.exception))
        self.assertNotIn("Apple Silicon", str(ctx.exception))

    def test_resolve_java_skips_rosetta_and_keeps_user_choice(self):
        from crit_launcher.minecraft import java

        intel = "/fake/intel/bin/java"
        native = "/fake/native/bin/java"
        with patch.object(java, "find_system_javas", lambda: [intel, native]), \
                patch.object(java, "java_runs_on_host", lambda path: path == native), \
                patch.object(java, "probe_java", lambda path: (17, "17.0.21")), \
                patch.object(java, "managed_java_path", lambda component: None), \
                patch.object(java.settings_store, "read", lambda: {}), \
                patch.object(java, "current_os_name", lambda: "osx"):
            self.assertEqual(java.resolve_java({"component": "java-runtime-gamma",
                                                "majorVersion": 17}), native)

        with tempfile.TemporaryDirectory(prefix="crit-configured-java-") as tmp:
            configured = _write_fake_java(Path(tmp) / "jdk" / "Contents" / "Home" / "bin" / "java")
            with patch.object(java, "find_system_javas", lambda: []), \
                    patch.object(java, "java_runs_on_host", lambda path: False), \
                    patch.object(java, "probe_java", lambda path: (8, "1.8.0_392")), \
                    patch.object(java, "managed_java_path", lambda component: None), \
                    patch.object(java.settings_store, "read",
                                 lambda: {"java_path": str(configured)}), \
                    patch.object(java, "current_os_name", lambda: "osx"):
                self.assertEqual(java.resolve_java({"component": "jre-legacy",
                                                    "majorVersion": 8}), str(configured))


class MacNativeLibraryTests(unittest.TestCase):

    @staticmethod
    def _lwjgl_libraries():
        def artifact(path):
            return {"artifact": {"path": path, "url": "https://libraries.minecraft.net/" + path,
                                 "size": 1, "sha1": "0" * 40}}

        return [
            {"name": "org.lwjgl:lwjgl:3.3.2",
             "downloads": artifact("org/lwjgl/lwjgl/3.3.2/lwjgl-3.3.2.jar")},
            {"name": "org.lwjgl:lwjgl:3.3.2:natives-macos",
             "downloads": artifact("org/lwjgl/lwjgl/3.3.2/lwjgl-3.3.2-natives-macos.jar"),
             "rules": [{"action": "allow", "os": {"name": "osx"}}]},
            {"name": "org.lwjgl:lwjgl:3.3.2:natives-macos-arm64",
             "downloads": artifact("org/lwjgl/lwjgl/3.3.2/lwjgl-3.3.2-natives-macos-arm64.jar"),
             "rules": [{"action": "allow", "os": {"name": "osx"}}]},
        ]

    def test_apple_silicon_skips_the_intel_macos_natives(self):
        from crit_launcher.minecraft import libraries

        with patch.object(libraries, "rules_allow", lambda rules, features: True):
            with patch.object(libraries, "current_os_name", lambda: "osx"), \
                    patch.object(libraries, "current_arch", lambda: "arm64"):
                entries, natives = libraries.collect_library_entries(self._lwjgl_libraries())
            self.assertEqual(natives, [])
            paths = [entry["path"] for entry in entries]
            self.assertIn("org/lwjgl/lwjgl/3.3.2/lwjgl-3.3.2-natives-macos-arm64.jar", paths)
            self.assertNotIn("org/lwjgl/lwjgl/3.3.2/lwjgl-3.3.2-natives-macos.jar", paths)

            with patch.object(libraries, "current_os_name", lambda: "osx"), \
                    patch.object(libraries, "current_arch", lambda: "64"):
                entries, _ = libraries.collect_library_entries(self._lwjgl_libraries())
            intel_paths = [entry["path"] for entry in entries]
            self.assertIn("org/lwjgl/lwjgl/3.3.2/lwjgl-3.3.2-natives-macos.jar", intel_paths)
            self.assertIn("org/lwjgl/lwjgl/3.3.2/lwjgl-3.3.2-natives-macos-arm64.jar", intel_paths)

            # Windows and Linux keep both artifacts exactly as Mojang lists them.
            for platform_name in ("windows", "linux"):
                with patch.object(libraries, "current_os_name", lambda name=platform_name: name), \
                        patch.object(libraries, "current_arch", lambda: "64"):
                    entries, _ = libraries.collect_library_entries(self._lwjgl_libraries())
                names = [entry["path"] for entry in entries]
                self.assertIn("org/lwjgl/lwjgl/3.3.2/lwjgl-3.3.2-natives-macos.jar", names)

    def test_natives_map_prefers_the_arm64_classifier_on_apple_silicon(self):
        from crit_launcher.minecraft import libraries

        lib = {
            "name": "org.lwjgl:lwjgl:3.3.1",
            "natives": {"osx": "natives-macos"},
            "downloads": {"classifiers": {
                "natives-macos": {"path": "a/natives-macos.jar", "url": "https://example/a.jar"},
                "natives-macos-arm64": {"path": "a/natives-macos-arm64.jar",
                                        "url": "https://example/b.jar"},
            }},
        }
        with patch.object(libraries, "current_os_name", lambda: "osx"), \
                patch.object(libraries, "current_arch", lambda: "arm64"):
            _, natives = libraries.collect_library_entries([lib])
        self.assertEqual([entry["path"] for entry in natives], ["a/natives-macos-arm64.jar"])

        with patch.object(libraries, "current_os_name", lambda: "osx"), \
                patch.object(libraries, "current_arch", lambda: "64"):
            _, natives = libraries.collect_library_entries([lib])
        self.assertEqual([entry["path"] for entry in natives], ["a/natives-macos.jar"])


class MacLaunchCommandTests(unittest.TestCase):

    ACCOUNT = {"name": "Steve", "uuid": "0" * 32, "type": "offline"}
    MODERN_ARGS = {"jvm": ["-Djava.library.path=${natives_directory}", "-cp", "${classpath}"],
                   "game": ["--username", "${auth_player_name}"]}

    def _meta(self, arguments=None, minecraft_arguments=None):
        meta = {"name": "Mac Instance", "version": "1.20.4", "classpath": ["libraries/x.jar"],
                "main_class": "net.minecraft.client.main.Main", "loader": "vanilla"}
        if arguments is not None:
            meta["arguments"] = arguments
        if minecraft_arguments is not None:
            meta["minecraft_arguments"] = minecraft_arguments
        return meta

    def _build(self, meta, platform_name):
        from crit_launcher.launch import command as launch_command

        with tempfile.TemporaryDirectory(prefix="crit-launch-cmd-") as tmp:
            base = Path(tmp) / meta["name"]
            with patch.object(launch_command, "instance_dir", lambda name: base / "instance"), \
                    patch.object(launch_command, "instance_game_dir", lambda name: base / "game"), \
                    patch.object(launch_command, "current_os_name", lambda: platform_name):
                return launch_command.build_launch_command(meta, self.ACCOUNT, 2048, "/usr/bin/java")

    def test_start_on_first_thread_is_restored_for_modern_macos_profiles(self):
        command = self._build(self._meta(arguments=self.MODERN_ARGS), "osx")
        self.assertEqual(command.count("-XstartOnFirstThread"), 1)
        self.assertEqual(command[0], "/usr/bin/java")

    def test_start_on_first_thread_is_not_duplicated(self):
        args = {"jvm": ["-XstartOnFirstThread", "-cp", "${classpath}"],
                "game": ["--username", "${auth_player_name}"]}
        command = self._build(self._meta(arguments=args), "osx")
        self.assertEqual(command.count("-XstartOnFirstThread"), 1)

    def test_legacy_macos_launch_is_left_as_mojang_ships_it(self):
        command = self._build(self._meta(minecraft_arguments="--username ${auth_player_name} "
                                                              "--gameDir ${game_directory}"), "osx")
        self.assertNotIn("-XstartOnFirstThread", command)

    def test_windows_and_linux_launches_are_unchanged(self):
        for platform_name in ("windows", "linux"):
            command = self._build(self._meta(arguments=self.MODERN_ARGS), platform_name)
            self.assertNotIn("-XstartOnFirstThread", command)


class MacShortcutTests(unittest.TestCase):

    def test_source_shortcut_quotes_the_instance_as_one_argument(self):
        from crit_launcher.instances import api_shortcuts

        with tempfile.TemporaryDirectory(prefix="crit-macos-shortcut-") as tmp:
            root = Path(tmp)
            home = root / "home"
            home.mkdir()
            entry_script = root / "source tree" / "crit.py"
            with patch.object(api_shortcuts, "IS_LINUX", False), \
                    patch.object(api_shortcuts, "IS_OSX", True), \
                    patch.object(api_shortcuts, "read_instance_meta",
                                 lambda name: {"name": name}), \
                    patch.object(api_shortcuts.Path, "home", classmethod(lambda cls: home)), \
                    patch.object(api_shortcuts, "ENTRY_SCRIPT", entry_script), \
                    patch.object(api_shortcuts.sys, "executable", "/usr/bin/python3"), \
                    patch.object(api_shortcuts.sys, "frozen", False, create=True):
                result = api_shortcuts.ShortcutsApi().create_desktop_shortcut("My Instance")

            self.assertTrue(result["success"], result)
            shortcut = Path(result["path"])
            self.assertEqual(shortcut.parent, home / "Desktop")
            self.assertEqual(shortcut.suffix, ".command")
            self.assertTrue(shortcut.stat().st_mode & 0o100)
            lines = shortcut.read_text(encoding="utf-8").splitlines()
            self.assertEqual(lines[0], "#!/bin/sh")
            self.assertEqual(shlex.split(lines[1].removeprefix("exec ")),
                             ["/usr/bin/python3", str(entry_script),
                              "--launch-instance", "My Instance"])

    def test_frozen_shortcut_opens_the_app_bundle_with_the_instance(self):
        from crit_launcher.instances import api_shortcuts

        with tempfile.TemporaryDirectory(prefix="crit-macos-app-shortcut-") as tmp:
            root = Path(tmp)
            home = root / "home"
            home.mkdir()
            executable = (root / "Applications" / "Crit Launcher.app" / "Contents"
                          / "MacOS" / "Crit Launcher")
            executable.parent.mkdir(parents=True)
            with patch.object(api_shortcuts, "IS_LINUX", False), \
                    patch.object(api_shortcuts, "IS_OSX", True), \
                    patch.object(api_shortcuts, "read_instance_meta",
                                 lambda name: {"name": name}), \
                    patch.object(api_shortcuts.Path, "home", classmethod(lambda cls: home)), \
                    patch.object(api_shortcuts.sys, "executable", str(executable)), \
                    patch.object(api_shortcuts.sys, "frozen", True, create=True):
                result = api_shortcuts.ShortcutsApi().create_desktop_shortcut("Test")

            self.assertTrue(result["success"], result)
            script = Path(result["path"]).read_text(encoding="utf-8")
            bundle = Path(str(executable)).resolve().parents[2]
            self.assertEqual(shlex.split(script.splitlines()[1].removeprefix("exec ")),
                             ["/usr/bin/open", "-n", "-a", str(bundle),
                              "--args", "--launch-instance", "Test"])

    def test_unsupported_platform_still_reports_clearly(self):
        if os.name == "nt":
            self.skipTest("Windows hosts take the .lnk path")
        from crit_launcher.instances import api_shortcuts

        with patch.object(api_shortcuts, "IS_LINUX", False), \
                patch.object(api_shortcuts, "IS_OSX", False):
            result = api_shortcuts.ShortcutsApi().create_desktop_shortcut("Test")
        self.assertFalse(result["success"])
        self.assertIn("not supported", result["error"])


class MacWindowTests(unittest.TestCase):

    def test_native_window_calls_are_inert_on_macos(self):
        from crit_launcher.ui import api_window

        api = api_window.WindowApi()
        api._window = None
        api._closing = False
        with patch.object(api_window, "sys", SimpleNamespace(platform="darwin")):
            self.assertEqual(api.window_control("close"), {"success": False})
            self.assertEqual(api.window_drag(), {"success": False})
            self.assertFalse(api.get_window_state()["success"])
            self.assertFalse(api.enable_custom_titlebar()["success"])


class MacCrashHintTests(unittest.TestCase):

    def test_apple_silicon_native_failures_are_explained(self):
        from crit_launcher.launch import crash

        with patch.object(crash, "current_os_name", lambda: "osx"):
            native = crash._explain_crash(
                "java.lang.UnsatisfiedLinkError: no lwjgl in java.library.path")
            self.assertIn("Rosetta", native)
            arch = crash._explain_crash(
                "java.lang.UnsatisfiedLinkError: ... mach-o, but wrong architecture")
            self.assertIn("arm64", arch)
            thread = crash._explain_crash(
                "org.lwjgl.glfw.GLFWErrorCallbackI: NSInternalInconsistencyException: "
                "NSWindow should only be instantiated on the main thread")
            self.assertIn("-XstartOnFirstThread", thread)

    def test_other_platforms_keep_the_generic_explanation(self):
        from crit_launcher.launch import crash

        tail = "java.lang.UnsatisfiedLinkError: no lwjgl in java.library.path"
        with patch.object(crash, "current_os_name", lambda: "windows"):
            message = crash._explain_crash(tail)
        self.assertNotIn("Rosetta", message)
        self.assertNotIn("Apple Silicon", message)


class CleanChildEnvTests(unittest.TestCase):

    def test_macos_children_drop_the_bundles_dyld_paths(self):
        from crit_launcher.core import system

        with patch.object(system, "IS_OSX", True):
            env = system._clean_child_env({
                "PATH": "/usr/bin",
                "DYLD_LIBRARY_PATH": "/Applications/Crit Launcher.app/Contents/Frameworks",
                "DYLD_FRAMEWORK_PATH": "/Applications/Crit Launcher.app/Contents/Frameworks",
                "DYLD_INSERT_LIBRARIES": "/Applications/Crit Launcher.app/Contents/libx.dylib",
            })
        self.assertEqual(env, {"PATH": "/usr/bin"})

    def test_linux_children_restore_the_original_library_path(self):
        from crit_launcher.core import system

        with patch.object(system, "IS_OSX", False):
            restored = system._clean_child_env({"LD_LIBRARY_PATH": "/bundle/libs",
                                                "LD_LIBRARY_PATH_ORIG": "/usr/lib"})
            dropped = system._clean_child_env({"LD_LIBRARY_PATH": "/bundle/libs"})
        self.assertEqual(restored["LD_LIBRARY_PATH"], "/usr/lib")
        self.assertNotIn("LD_LIBRARY_PATH_ORIG", restored)
        self.assertNotIn("LD_LIBRARY_PATH", dropped)

    def test_frozen_macos_wraps_child_processes(self):
        from crit_launcher.core import system

        real_popen = subprocess.Popen
        try:
            with patch.object(system, "IS_LINUX", False), \
                    patch.object(system, "IS_OSX", True), \
                    patch.object(system.sys, "frozen", True, create=True):
                system.install_clean_env_popen()
            self.assertTrue(getattr(subprocess.Popen, "_crit_clean_env", False))
        finally:
            subprocess.Popen = real_popen

        with patch.object(system, "IS_LINUX", False), \
                patch.object(system, "IS_OSX", True), \
                patch.object(system.sys, "frozen", False, create=True):
            system.install_clean_env_popen()
        self.assertFalse(getattr(subprocess.Popen, "_crit_clean_env", False))


if __name__ == "__main__":
    unittest.main()
