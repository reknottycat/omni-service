from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import unittest

from omni_service.telegram_native_profile import ProfileError, prepare_test_profile


@unittest.skipUnless(sys.platform.startswith("linux"), "Linux FD-relative profile preparation")
class ProfileTests(unittest.TestCase):
    label = "trial-01"
    name = "telegram-native-test-" + label

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.parent = Path(temporary.name)

    def prepare(self, parent=None, label=None, *, confirmed=True):
        return prepare_test_profile(str(self.parent if parent is None else parent),
                                    self.label if label is None else label,
                                    confirmed=confirmed)

    def test_no_creation_without_explicit_confirmation(self):
        for value in (False, None, 1):
            with self.assertRaisesRegex(ProfileError, "confirmation_required"):
                self.prepare(confirmed=value)
        self.assertEqual(list(self.parent.iterdir()), [])

    def test_preparation_creates_empty_private_directory(self):
        self.assertEqual(self.prepare(), {
            "state": "empty_profile_prepared", "profile": self.name,
            "authorization_started": False,
        })
        profile = self.parent / self.name
        self.assertEqual(stat.S_IMODE(profile.stat().st_mode), 0o700)
        self.assertEqual(profile.stat().st_uid, os.geteuid())
        self.assertEqual(list(profile.iterdir()), [])

    def test_existing_profile_is_never_reused_or_cleaned(self):
        profile = self.parent / self.name
        profile.mkdir(mode=0o700)
        with self.assertRaisesRegex(ProfileError, "profile_already_exists"):
            self.prepare()
        old = profile / "synthetic-db"
        old.write_text("fixture")
        with self.assertRaisesRegex(ProfileError, "profile_already_exists"):
            self.prepare()
        self.assertEqual(old.read_text(), "fixture")

    def test_symlink_destination_does_not_create_target(self):
        target = self.parent / "other"
        (self.parent / self.name).symlink_to(target)
        with self.assertRaisesRegex(ProfileError, "profile_already_exists"):
            self.prepare()
        self.assertFalse(target.exists())

    def test_symlink_ancestor_rejected(self):
        target = self.parent / "actual"
        target.mkdir(mode=0o700)
        (target / "inner").mkdir(mode=0o700)
        (self.parent / "link").symlink_to(target)
        with self.assertRaisesRegex(ProfileError, "profile_preparation_failed"):
            self.prepare(parent=self.parent / "link" / "inner")
        self.assertEqual(list((target / "inner").iterdir()), [])

    def test_public_parent_or_unsafe_labels_rejected(self):
        public = self.parent / "public"
        public.mkdir(mode=0o700)
        # The process umask can mask mkdir permissions; make the fixture explicit.
        public.chmod(0o755)
        self.assertEqual(stat.S_IMODE(public.stat().st_mode), 0o755)
        with self.assertRaisesRegex(ProfileError, "unsafe_parent"):
            self.prepare(parent=public)
        for label in ("../existing", "a" * 49, " account", "/absolute", ""):
            with self.assertRaisesRegex(ProfileError, "invalid_test_label"):
                self.prepare(label=label)
        self.assertEqual(list(public.iterdir()), [])

    def test_two_contenders_cannot_adopt_same_profile(self):
        def run():
            try:
                return self.prepare()["state"]
            except ProfileError as exc:
                return str(exc)

        with ThreadPoolExecutor(2) as workers:
            self.assertCountEqual(workers.map(lambda _: run(), range(2)),
                                  ("empty_profile_prepared", "profile_already_exists"))

    def test_cli_json_reports_preparation_only(self):
        argv = [sys.executable, "-m", "omni_service.telegram_native_profile",
                "--parent", str(self.parent), "--test-label", self.label]
        denied = subprocess.run(argv, capture_output=True, text=True, timeout=10)
        self.assertEqual(denied.returncode, 2)
        self.assertEqual(json.loads(denied.stdout)["reason"], "confirmation_required")
        ready = subprocess.run(argv + ["--confirm-empty-test-profile"],
                               capture_output=True, text=True, timeout=10, check=True)
        self.assertFalse(json.loads(ready.stdout)["authorization_started"])
        self.assertNotIn(str(self.parent), ready.stdout)
