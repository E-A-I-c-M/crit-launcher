# macOS build and release

This folder builds the native Apple Silicon app that the in-app updater installs.
It is a PyInstaller **onedir, windowed** bundle named `CritLauncher.app`, zipped as
exactly `CritLauncher-macOS-arm64.zip`. The zip's only top-level entry is
`CritLauncher.app/`; there is no `__MACOSX`, no `._` AppleDouble file and no traversal.

```sh
# Native arm64 Python 3.11+; everything stays in dist-macos/ and build-macos/.
CRIT_MAC_RELEASE_TAG=v1.9-mac CRIT_MAC_BUILD_VERSION=1 ./packaging/macos/build.sh
```

Outputs:

- `dist-macos/CritLauncher.app` — ad-hoc signed, verified with
  `codesign --verify --deep --strict`.
- `dist-macos/CritLauncher-macOS-arm64.zip` — made with
  `ditto -c -k --keepParent --norsrc --noextattr CritLauncher.app`, then checked by
  `check_zip.py`.
- `build-macos/` — venv, PyInstaller work dir, TMPDIR and pip cache (ignored).

The bundle identifier stays `xyz.critlauncher.crit` so existing installs update in
place. `build.sh` stamps the built `Contents/Info.plist` with:

| Key | Value |
| --- | --- |
| `CFBundleExecutable` | `CritLauncher` |
| `CFBundleIdentifier` | `xyz.critlauncher.crit` |
| `CFBundleShortVersionString` | numeric tag, e.g. `v1.9-mac` → `1.9` |
| `CFBundleVersion` | `CRIT_MAC_BUILD_VERSION` (CI: run number) |
| `CritLauncherReleaseTag` | exact release tag, e.g. `v1.9-mac` |
| `LSRequiresNativeExecution` | `true` |

It also writes `Contents/Resources/crit_launcher_build.json` with the same versions
and the asset name. The frozen app reads `CritLauncherReleaseTag`, so it knows its
full release label while Finder still shows a numeric short version.

## Release workflow

`.github/workflows/build-mac.yml` runs on `v*` tags and on `workflow_dispatch`
(used by the upstream mirror) on `macos-latest` (arm64). It builds, runs the tests
and the packaged `--check-macos-build` smoke test, verifies the bundle and zip,
signs `CritLauncher-macOS-arm64.zip` with `CRIT_MAC_UPDATE_SIGNING_KEY`, and
publishes the zip plus `SHA256SUMS` and `SHA256SUMS.sig`.

It refuses to overwrite any of those three assets on an existing release; a new
release is created as a draft, assets are uploaded, and only then is it published.
The private key is written only under `$RUNNER_TEMP`, mode `0600`, and removed in
an `EXIT` trap and an `always()` cleanup step.

`.github/workflows/mirror-upstream.yml` checks the official
`snigglaberry/crit-launcher` releases every six hours (or manually). It is the only
path that follows upstream: it merges the upstream release tag into the fork,
creates `vX.Y-mac`, opens a draft release with the upstream notes, and dispatches
the signed build. A published macOS build is what the app installs; an upstream
release without one is not offered.

The app is ad-hoc signed, not Developer ID signed or notarized. macOS may ask for
approval on first launch.
