"""Per-profile itch.io credential storage and rotation."""

import os
from pathlib import Path
import sqlite3
import stat
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from supervisor.itch_config import SCOPES
from supervisor.itch_credentials import Credentials


class Vault(unittest.TestCase):
    def setUp(self):
        from library.store import Store
        directory = self.enterContext(tempfile.TemporaryDirectory())
        self.store = Store(directory)
        self.addCleanup(self.store.close)
        self.first = self.store.active
        self.second = self.store.profile_command("add_profile", {"name": "Second"}, False)["id"]
        self.vault = Credentials(self.store)
        self.path = self.vault.path

    def save(self, **options):
        values = dict(profile=self.first, expected=None, account_id=55, username="bob", token="test-private-token",
                      client_id="test-client", scopes=SCOPES)
        return self.vault.save(**dict(values, **options))

    def test_revision_rotation_and_cancellation(self):
        original = self.save()
        self.assertEqual(self.vault.get(self.first), original)
        self.assertNotIn(original.token, repr(original))
        self.assertIsNone(self.vault.get(self.first, metadata_only=True).token)
        self.assertNotIn(original.token, "".join(self.store.db.iterdump()))
        self.assertEqual(stat.S_IMODE(self.path.stat().st_mode), 0o700)
        first_file, = self.path.iterdir()
        self.assertEqual(stat.S_IMODE(first_file.stat().st_mode), 0o600)
        changed = self.save(username="new", expected=original.revision)
        self.assertNotEqual(changed.revision, original.revision)
        self.assertFalse(first_file.exists())
        self.assertFalse(self.vault.invalidate(self.first, original.revision))
        with self.assertRaises(ValueError):
            self.save(expected=original.revision)
        with self.assertRaises(ValueError):
            self.save(expected=changed.revision, account_id=56)
        self.assertEqual(self.vault.get(self.first), changed)
        self.assertTrue(self.vault.invalidate(self.first, changed.revision))
        expired = self.vault.get(self.first)
        self.assertIsNone(expired.token)
        self.assertFalse(expired.connected)
        self.assertEqual(expired.account_id, 55)
        self.assertNotEqual(expired.revision, changed.revision)
        with self.assertRaises(ValueError):
            self.save(expected=expired.revision, account_id=56)
        replaced = self.save(expected=expired.revision, account_id=56, replace=True)
        self.assertEqual(self.vault.get(self.first), replaced)

    def test_shared_token_has_one_copy_per_profile_and_no_backfill(self):
        first = self.save()
        second = self.save(profile=self.second)
        self.assertEqual(len(list(self.path.iterdir())), 2)
        self.assertTrue(self.vault.disconnect(self.first))
        self.assertIsNone(self.vault.get(self.first))
        self.assertFalse(self.vault.disconnect(self.first))
        self.assertEqual(self.vault.get(self.second), second)
        self.assertFalse(self.vault.invalidate(self.second, first.revision))
        self.store.profile_command("delete_profile", {"id": self.second}, False)
        self.assertIsNone(self.vault.get(self.second))
        (self.path / ("a" * 64)).write_text("orphan")
        Credentials(self.store)
        self.assertEqual(list(self.path.iterdir()), [])

    def test_missing_or_unsafe_files_never_yield_tokens(self):
        self.save()
        path, = self.path.iterdir()
        path.chmod(0o640)
        self.assertIsNone(self.vault.get(self.first).token)
        outside = self.path.parent / "outside"
        path.rename(outside)
        outside.chmod(0o600)
        path.symlink_to(outside)
        self.assertIsNone(self.vault.get(self.first).token)
        self.vault.disconnect(self.first)
        self.assertTrue(outside.exists())
        self.path.rmdir()
        self.path.symlink_to(outside.parent)
        with self.assertRaises(OSError):
            self.save()

    def test_failed_rotation_preserves_previous_credential(self):
        previous = self.save()
        with patch.object(os, "fsync", side_effect=OSError), self.assertRaises(OSError):
            self.save(expected=previous.revision)
        with self.assertRaises(sqlite3.IntegrityError):
            self.save(profile="unknown")
        self.assertEqual(self.vault.get(self.first), previous)
        self.assertEqual(len(list(self.path.iterdir())), 1)
        for changes in ({"scopes": "profile:me"}, {"account_id": True}, {"token": "a\nb"}, {"username": ""}):
            with self.assertRaises(ValueError):
                self.save(expected=previous.revision, **changes)
