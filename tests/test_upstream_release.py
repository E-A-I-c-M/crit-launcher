import tempfile
import unittest
from pathlib import Path

from crit_launcher.updates.upstream_release import mirror_tag, pick, stamp_version, version_of


class UpstreamReleaseTests(unittest.TestCase):
    def test_versions_and_mirror_tags(self):
        self.assertEqual(version_of("v1.9"), "1.9")
        self.assertEqual(version_of("v1.10.2-mac"), "1.10.2")
        self.assertIsNone(version_of("nightly"))
        self.assertEqual(mirror_tag("v1.9"), "v1.9-mac")
        self.assertEqual(mirror_tag("v1.9-mac"), "v1.9-mac")

    def test_picks_newest_unmirrored_stable_release(self):
        upstream = [
            {"tag_name": "v1.9", "draft": False, "prerelease": False, "published_at": "2026-11-26"},
            {"tag_name": "v1.10", "draft": False, "prerelease": False, "published_at": "2026-12-01"},
            {"tag_name": "v2.0", "draft": True, "prerelease": False},
            {"tag_name": "v2.1", "draft": False, "prerelease": True},
            {"tag_name": "nightly", "draft": False, "prerelease": False},
        ]
        mirror = [{"tag_name": "v1.9-mac"}]
        self.assertEqual(pick(upstream, mirror)["mirror_tag"], "v1.10-mac")
        mirror.append({"tag_name": "v1.10-mac"})
        self.assertEqual(pick(upstream, mirror), {})

    def test_stamps_only_the_version_line(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "version.py"
            path.write_text('"""doc"""\nAPP_VERSION = "1.0.0"\nOTHER = 1\n', encoding="utf-8")
            stamp_version(path, "1.9")
            self.assertEqual(path.read_text(encoding="utf-8"),
                             '"""doc"""\nAPP_VERSION = "1.9"\nOTHER = 1\n')
            with self.assertRaises(ValueError):
                stamp_version(path, "not-a-version")


if __name__ == "__main__":
    unittest.main()
