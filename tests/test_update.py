"""Tests for engine/update.py: python3 -m unittest discover tests   (no network, no real data folder)"""
import datetime as dt
import io
import os
import shutil
import sys
import tempfile
import unittest
import zipfile

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO, "engine"))
import update  # noqa: E402


class GitHub:
    """Stands in for GitHub: serves this repo as version `version`, with optional file changes."""

    def __init__(self, version, changes=None, drop=()):
        self.version, self.changes, self.drop, self.calls = version, dict(changes or {}), set(drop), []
        self.changes["engine/VERSION"] = version + "\n"
        self.changes["CHANGELOG.md"] = f"# x\n\n## {version} (today)\n\n- New thing\n  on two lines\n- Other\n\n## 1.0.0\n\n- Old\n"

    def __call__(self, url):
        self.calls.append(url)
        if "raw.githubusercontent" in url:
            return 200, self.changes[url.split("/main/")[1]].encode(), {}
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as z:
            for base, dirs, files in os.walk(REPO):
                dirs[:] = [d for d in dirs if d not in (".git", "__pycache__", "demo")]
                for f in files:
                    rel = os.path.relpath(os.path.join(base, f), REPO).replace(os.sep, "/")
                    if rel not in self.drop and rel not in self.changes:
                        z.write(os.path.join(base, f), "claudromos-main/" + rel)
            for rel, text in self.changes.items():
                z.writestr("claudromos-main/" + rel, text)
        return 200, buf.getvalue(), {}


class UpdateTest(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.root)
        os.makedirs(self.p(".claudromos"))
        update.install_engine(REPO, self.root)
        update._write(self.p(".claudromos/VERSION"), "1.0.0\n")
        update._write(self.p(".claudromos/config.json"), "{}")
        update._write(self.p("athlete.md"), "mine")
        self.logs = []

    def p(self, rel):
        return os.path.join(self.root, *rel.split("/"))

    def read(self, rel):
        return update._read(self.p(rel))

    def apply(self, gh, rebuild=lambda: "ok"):
        return update.apply(self.root, gh, rebuild, self.logs.append)

    def test_check_offers_with_notes_and_once_a_day(self):
        gh = GitHub("9.0.0")
        self.assertEqual(update.check(self.root, gh), "9.0.0")
        self.assertEqual(update.notice(self.root)["notes"], ["New thing on two lines", "Other"])
        n = len(gh.calls)
        self.assertEqual(update.check(self.root, gh), "9.0.0")
        self.assertEqual(len(gh.calls), n)
        self.assertEqual(self.read(".claudromos/VERSION"), "1.0.0\n")        # noticing installs nothing

    def test_no_offer_for_same_or_older(self):
        for v in ("1.0.0", "0.9.9"):
            self.assertIsNone(update.check(self.root, GitHub(v), force=True))
            self.assertIsNone(update.notice(self.root))

    def test_versions_compare_as_numbers(self):
        update._write(self.p(".claudromos/VERSION"), "1.9.0")
        self.assertEqual(update.check(self.root, GitHub("1.10.0")), "1.10.0")

    def test_off_makes_no_requests(self):
        update.set_channel(self.root, "off")
        gh = GitHub("9.0.0")
        self.assertIsNone(update.check(self.root, gh, force=True))
        self.assertEqual(gh.calls, [])

    def test_apply(self):
        update._write(self.p(".claudromos/tools/gone.py"), "x = 1")
        update._write(self.p("AGENTS.md"), "my own edits")
        self.assertTrue(self.apply(GitHub("9.0.0", {"engine/tools/fresh.py": "y = 2\n"})), self.logs)
        self.assertEqual(self.read(".claudromos/VERSION").strip(), "9.0.0")
        self.assertTrue(os.path.exists(self.p(".claudromos/tools/fresh.py")))
        self.assertFalse(os.path.exists(self.p(".claudromos/tools/gone.py")))
        self.assertIsNone(update.notice(self.root))
        self.assertEqual((self.read("AGENTS.md"), self.read("athlete.md"), self.read(".claudromos/config.json")),
                         ("my own edits", "mine", "{}"))
        self.assertIn(update.GENERATED, self.read("README.md"))

    def assert_unchanged_after_failure(self, before):
        self.assertEqual(self.read(".claudromos/VERSION"), "1.0.0\n")
        self.assertEqual(self.read(".claudromos/sync.py"), before)
        n = update.notice(self.root)
        self.assertEqual((n["available"], n["failed"]["version"]), ("9.0.0", "9.0.0"))

    def test_rolls_back_when_the_dashboard_fails(self):
        before = self.read(".claudromos/sync.py")
        gh = GitHub("9.0.0", {"engine/sync.py": "z = 3\n", "engine/tools/fresh.py": "y = 2\n"})
        self.assertFalse(self.apply(gh, lambda: "failed"))
        self.assert_unchanged_after_failure(before)
        self.assertFalse(os.path.exists(self.p(".claudromos/tools/fresh.py")))
        self.assertTrue(self.apply(GitHub("9.0.0")))                          # and a later try can work

    def test_bad_downloads_change_nothing(self):
        before = self.read(".claudromos/sync.py")
        for gh in (GitHub("9.0.0", {"engine/sync.py": "def broken(:\n"}), GitHub("9.0.0", drop=["engine/tools/build.py"])):
            self.assertFalse(self.apply(gh, lambda: self.fail("must not be installed")))
            self.assert_unchanged_after_failure(before)

    def test_request_is_used_once(self):
        self.assertFalse(update.take_request(self.root))
        update._write(self.p(".claudromos/update-request"), "")
        self.assertTrue(update.take_request(self.root))
        self.assertFalse(update.take_request(self.root))

    def test_repo_is_releasable(self):
        v = update.verify_release(REPO)
        with open(os.path.join(REPO, "CHANGELOG.md"), encoding="utf-8") as f:
            self.assertIn(f"## {v} ", f.read())

    def test_unreadable_check_time_is_ignored(self):
        update.save_info(self.root, {"checked": dt.date.today().isoformat()})
        self.assertEqual(update.check(self.root, GitHub("9.0.0")), "9.0.0")


if __name__ == "__main__":
    unittest.main()
