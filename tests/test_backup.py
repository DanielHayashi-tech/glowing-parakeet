import json
import os
import sqlite3
import tempfile
import unittest
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from tests import _path  # noqa: F401
import backup

NOW = datetime(2026, 12, 8, 9, 0, tzinfo=timezone.utc)


def make_db(path, activities=3):
    connection = sqlite3.connect(path)
    connection.executescript("""
        CREATE TABLE activities (id INTEGER PRIMARY KEY, name TEXT);
        CREATE TABLE wellness_daily (day TEXT PRIMARY KEY, steps INTEGER);
    """)
    connection.executemany("INSERT INTO activities(name) VALUES (?)", [(f"run {i}",) for i in range(activities)])
    connection.execute("INSERT INTO wellness_daily VALUES ('2026-12-07', 9000)")
    connection.commit()
    connection.close()


class Workspace(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.db = self.root / "data_hub.db"
        self.archive = self.root / "archive"
        self.dest = self.root / "backups"
        make_db(self.db)
        (self.archive / "2026-12-06").mkdir(parents=True)
        (self.archive / "2026-12-06" / "a.fit").write_bytes(b"fit-a")
        (self.archive / "2026-12-07").mkdir()
        (self.archive / "2026-12-07" / "b.fit").write_bytes(b"fit-b")

    def run_backup(self, **kwargs):
        return backup.run_backup(self.db, self.archive, self.dest, NOW, **kwargs)


class DatabaseBackupTests(Workspace):
    def test_snapshot_is_verified_and_matches_source(self):
        status = self.run_backup()
        self.assertTrue(status["ok"], status.get("error"))
        self.assertEqual(status["database"]["integrity"], "ok")
        self.assertEqual(status["database"]["rows"], {"activities": 3, "wellness_daily": 1})
        copy = self.dest / "db" / status["database"]["file"]
        self.assertEqual(backup.verify_database(copy), {"activities": 3, "wellness_daily": 1})
        self.assertEqual(list((self.dest / "db").glob(".*part")), [])

    def test_source_is_not_modified(self):
        before = self.db.read_bytes()
        self.run_backup()
        self.assertEqual(self.db.read_bytes(), before)

    def test_backup_while_source_has_an_open_writer(self):
        writer = sqlite3.connect(self.db)
        writer.execute("INSERT INTO activities(name) VALUES ('new')")
        writer.commit()
        status = self.run_backup()
        writer.close()
        self.assertTrue(status["ok"], status.get("error"))
        self.assertEqual(status["database"]["rows"]["activities"], 4)

    def test_corrupt_backup_is_detected(self):
        self.run_backup()
        copy = next((self.dest / "db").glob("data_hub-*.db"))
        data = bytearray(copy.read_bytes())
        data[4096 * 1 : 4096 * 1 + 200] = b"\xff" * 200
        copy.write_bytes(bytes(data))
        with self.assertRaises(backup.BackupError):
            backup.verify_database(copy)

    def test_non_database_file_is_rejected(self):
        junk = self.root / "junk.db"
        junk.write_bytes(b"not a database" * 100)
        with self.assertRaises(backup.BackupError):
            backup.verify_database(junk)

    def test_failed_snapshot_keeps_the_previous_good_backup(self):
        self.run_backup()
        good = next((self.dest / "db").glob("data_hub-*.db"))
        good_bytes = good.read_bytes()
        self.db.write_bytes(b"corrupted source" * 1000)
        status = self.run_backup()
        self.assertFalse(status["ok"])
        self.assertIn("error", status)
        self.assertEqual(good.read_bytes(), good_bytes)
        self.assertEqual(list((self.dest / "db").glob(".*part")), [])

    def test_missing_source_is_a_recorded_failure(self):
        self.db.unlink()
        status = self.run_backup()
        self.assertFalse(status["ok"])

    def test_same_day_rerun_replaces_the_file_not_adds_one(self):
        self.run_backup()
        make_db_extra = sqlite3.connect(self.db)
        make_db_extra.execute("INSERT INTO activities(name) VALUES ('later')")
        make_db_extra.commit()
        make_db_extra.close()
        status = self.run_backup()
        self.assertEqual(len(list((self.dest / "db").glob("data_hub-*.db"))), 1)
        self.assertEqual(status["database"]["rows"]["activities"], 4)


class RetentionTests(Workspace):
    def test_keeps_newest_fourteen_and_ignores_other_files(self):
        db_dir = self.dest / "db"
        db_dir.mkdir(parents=True)
        for offset in range(20):
            day = date(2026, 11, 1) + timedelta(days=offset)
            (db_dir / f"data_hub-{day.isoformat()}.db").write_bytes(b"x")
        (db_dir / "notes.txt").write_text("keep me")
        (db_dir / "data_hub-pre-milestone.db").write_bytes(b"keep")
        removed = backup.apply_retention(self.dest)
        remaining = sorted(p.name for p in db_dir.glob("data_hub-2*.db"))
        self.assertEqual(len(removed), 6)
        self.assertEqual(len(remaining), 14)
        self.assertEqual(remaining[0], "data_hub-2026-11-07.db")
        self.assertTrue((db_dir / "notes.txt").exists())
        self.assertTrue((db_dir / "data_hub-pre-milestone.db").exists())

    def test_no_retention_when_a_backup_fails(self):
        db_dir = self.dest / "db"
        db_dir.mkdir(parents=True)
        for offset in range(14):
            day = date(2026, 11, 1) + timedelta(days=offset)
            (db_dir / f"data_hub-{day.isoformat()}.db").write_bytes(b"x")
        self.db.unlink()
        self.assertFalse(self.run_backup()["ok"])
        self.assertEqual(len(list(db_dir.glob("data_hub-2*.db"))), 14)

    def test_does_not_touch_files_outside_the_backup_folder(self):
        milestone = self.root / "data_hub.pre-milestone1.bak"
        milestone.write_bytes(b"old milestone backup")
        self.run_backup()
        self.assertEqual(milestone.read_bytes(), b"old milestone backup")


class ArchiveMirrorTests(Workspace):
    def test_first_run_copies_second_run_copies_nothing(self):
        first = self.run_backup()
        self.assertEqual(first["archive"]["copied"], 2)
        second = self.run_backup()
        self.assertEqual(second["archive"]["copied"], 0)
        self.assertEqual(second["archive"]["unchanged"], 2)

    def test_new_file_is_added_and_changed_file_is_recopied(self):
        self.run_backup()
        (self.archive / "2026-12-08").mkdir()
        (self.archive / "2026-12-08" / "c.fit").write_bytes(b"fit-c")
        (self.archive / "2026-12-06" / "a.fit").write_bytes(b"fit-a-changed")
        status = self.run_backup()
        self.assertEqual(status["archive"]["copied"], 2)
        self.assertEqual((self.dest / "archive" / "2026-12-06" / "a.fit").read_bytes(), b"fit-a-changed")

    def test_source_removal_does_not_delete_from_the_mirror(self):
        self.run_backup()
        (self.archive / "2026-12-07" / "b.fit").unlink()
        status = self.run_backup()
        self.assertTrue((self.dest / "archive" / "2026-12-07" / "b.fit").exists())
        self.assertEqual(status["archive"]["only_in_mirror"], 1)

    def test_only_fit_files_are_mirrored(self):
        (self.archive / ".gitkeep").write_text("")
        (self.archive / "2026-12-06" / "secrets.env").write_text("KEY=secret")
        (self.archive / "2026-12-06" / "notes.txt").write_text("hello")
        (self.archive / ".hidden.fit").write_bytes(b"hidden")
        self.run_backup()
        names = sorted(p.name for p in (self.dest / "archive").rglob("*") if p.is_file())
        self.assertEqual(names, ["a.fit", "b.fit"])

    def test_symlinks_are_not_followed(self):
        outside = self.root / "outside.fit"
        outside.write_bytes(b"outside")
        (self.archive / "link.fit").symlink_to(outside)
        self.run_backup()
        self.assertFalse((self.dest / "archive" / "link.fit").exists())

    def test_verify_archive_finds_missing_and_altered_files(self):
        self.run_backup()
        self.assertEqual(backup.verify_archive(self.archive, self.dest), [])
        (self.dest / "archive" / "2026-12-06" / "a.fit").write_bytes(b"fit-X")  # same size, different content
        (self.dest / "archive" / "2026-12-07" / "b.fit").unlink()
        problems = backup.verify_archive(self.archive, self.dest)
        self.assertEqual(len(problems), 2)


class ExclusionAndDestinationTests(Workspace):
    def test_credentials_are_never_copied(self):
        (self.root / ".env").write_text("GARMIN_API_KEY=secret")
        (self.root / "runtime.key").write_text("secret")
        (self.root / "corre-cortes.yaml").write_text("api_key: secret")
        self.run_backup()
        copied = [p for p in self.dest.rglob("*") if p.is_file()]
        for path in copied:
            self.assertNotIn(b"secret", path.read_bytes() if path.suffix != ".db" else b"", str(path))
        self.assertFalse(any(p.name in {".env", "runtime.key", "corre-cortes.yaml"} for p in copied))

    def test_onedrive_destination_is_refused(self):
        for bad in ("/Users/x/Library/CloudStorage/OneDrive-NODAAI/backups", "/Users/x/OneDrive - Work/b"):
            with self.assertRaises(backup.BackupError):
                backup.check_destination(bad)

    def test_onedrive_destination_is_a_recorded_failure_and_writes_nothing(self):
        status = backup.run_backup(self.db, self.archive, self.root / "OneDrive-Work" / "b", NOW)
        self.assertFalse(status["ok"])
        self.assertFalse((self.root / "OneDrive-Work").exists())

    def test_concurrent_run_is_refused(self):
        import fcntl
        self.dest.mkdir(parents=True)
        held = open(self.dest / ".lock", "w")
        fcntl.flock(held, fcntl.LOCK_EX)
        try:
            status = self.run_backup()
        finally:
            held.close()
        self.assertFalse(status["ok"])
        self.assertIn("already running", status["error"])


class OffsiteAndStatusTests(Workspace):
    def test_offsite_not_configured_by_default(self):
        status = self.run_backup(offsite=lambda dest: backup.run_offsite(dest, command=""))
        self.assertEqual(status["offsite"], {"configured": False})
        self.assertTrue(status["ok"])

    def test_offsite_command_gets_the_destination_and_no_shell(self):
        calls = []

        class Done:
            returncode, stdout, stderr = 0, "", ""

        def runner(argv, env, **kwargs):
            calls.append((argv, env["CORRE_BACKUP_DIR"]))
            return Done()

        result = backup.run_offsite(self.dest, command="rclone sync 'a b' remote:x", runner=runner)
        self.assertTrue(result["ok"])
        self.assertEqual(calls[0][0], ["rclone", "sync", "a b", "remote:x"])
        self.assertEqual(calls[0][1], str(self.dest))

    def test_offsite_failure_is_a_warning_not_a_local_failure(self):
        status = self.run_backup(offsite=lambda dest: {"configured": True, "ok": False, "message": "exit 1: no network"})
        self.assertTrue(status["ok"])
        self.assertIn("off-machine copy failed", status["warning"])
        self.assertIsNotNone(backup.notification_for(status, {}, NOW))

    def test_failure_status_keeps_last_success_and_is_notified_once_per_window(self):
        good = self.run_backup()
        self.db.unlink()
        failed = self.run_backup(previous=good)
        self.assertFalse(failed["ok"])
        self.assertEqual(failed["last_success_at"], good["last_success_at"])
        note = backup.notification_for(failed, good, NOW)
        self.assertEqual(note[0], "Corre Cortes backup failed")
        recent = dict(good, failure_notified_at=(NOW - timedelta(hours=1)).isoformat())
        self.assertIsNone(backup.notification_for(failed, recent, NOW))
        stale = dict(good, failure_notified_at=(NOW - timedelta(hours=13)).isoformat())
        self.assertIsNotNone(backup.notification_for(failed, stale, NOW))

    def test_success_is_quiet(self):
        self.assertIsNone(backup.notification_for(self.run_backup(), {}, NOW))

    def test_overdue(self):
        self.assertTrue(backup.overdue({}, NOW))
        self.assertFalse(backup.overdue({"last_success_at": (NOW - timedelta(hours=20)).isoformat()}, NOW))
        self.assertTrue(backup.overdue({"last_success_at": (NOW - timedelta(hours=40)).isoformat()}, NOW))

    def test_status_file_round_trip(self):
        path = self.root / "s" / "last.json"
        backup.write_status({"ok": True}, [path])
        self.assertEqual(backup.read_status(path), {"ok": True})
        self.assertEqual(backup.read_status(self.root / "missing.json"), {})


class FreshnessTests(Workspace):
    def good_status(self, hours_ago=2, **extra):
        status = {"ok": True, "last_success_at": (NOW - timedelta(hours=hours_ago)).isoformat(), "offsite": {"configured": False}}
        status.update(extra)
        return status

    def describe(self, status, with_files=True):
        if with_files:
            self.run_backup()
        return backup.describe_status(status, NOW, self.dest if with_files else self.root / "nothing")

    def test_fresh_backup_is_ok(self):
        summary = self.describe(self.good_status())
        self.assertEqual((summary["state"], summary["needs_attention"], summary["offsite"]), ("ok", False, "not_configured"))
        self.assertEqual(summary["hours_since_success"], 2.0)

    def test_never_ran(self):
        self.assertEqual(backup.describe_status({}, NOW)["state"], "never")
        self.assertTrue(backup.describe_status(None, NOW)["needs_attention"])

    def test_stale_even_though_nothing_failed(self):
        summary = self.describe(self.good_status(hours_ago=50))
        self.assertEqual(summary["state"], "stale")
        self.assertIn("50 hours", summary["message"])

    def test_boundary_is_thirty_six_hours(self):
        self.assertEqual(self.describe(self.good_status(hours_ago=35))["state"], "ok")
        self.assertEqual(self.describe(self.good_status(hours_ago=37))["state"], "stale")

    def test_failed_attempt_after_a_recent_success(self):
        summary = self.describe(self.good_status(ok=False, error="BackupError: disk full"))
        self.assertEqual(summary["state"], "failed")
        self.assertIn("disk full", summary["message"])

    def test_success_recorded_but_backup_files_gone(self):
        self.assertEqual(self.describe(self.good_status(), with_files=False)["state"], "missing_files")

    def test_offsite_failure_is_reported_separately(self):
        summary = self.describe(self.good_status(offsite={"configured": True, "ok": False, "message": "x"}))
        self.assertEqual((summary["state"], summary["offsite"]), ("offsite_failed", "failed"))
        ok = self.describe(self.good_status(offsite={"configured": True, "ok": True}))
        self.assertEqual((ok["state"], ok["offsite"]), ("ok", "ok"))

    def test_no_success_ever_recorded_is_stale(self):
        self.assertEqual(backup.describe_status({"ok": False, "error": "x"}, NOW)["state"], "stale")

    def test_context_gets_a_note_only_when_attention_is_needed(self):
        import training_context
        quiet = training_context.with_backup({"notes": []}, backup.describe_status(self.good_status(), NOW))
        self.assertEqual(quiet["notes"], [])
        self.assertEqual(quiet["backup"]["state"], "ok")
        loud = training_context.with_backup({"notes": []}, backup.describe_status(self.good_status(hours_ago=60), NOW))
        self.assertIn("Backups:", loud["notes"][0])
        warn_only = training_context.with_backup({"notes": []}, backup.describe_status(self.good_status(offsite={"configured": True, "ok": False}), NOW))
        self.assertEqual(warn_only["notes"], [])
        self.assertEqual(training_context.with_backup({"notes": []}, None), {"notes": []})


class RestoreTests(Workspace):
    def test_full_restore_into_a_new_folder_matches_and_leaves_production_alone(self):
        self.run_backup()
        production_db = self.db.read_bytes()
        target = self.root / "restore-test"
        result = backup.restore_to(target, self.dest, [self.db, self.archive])
        self.assertEqual(result["database_rows"], {"activities": 3, "wellness_daily": 1})
        self.assertEqual(result["archive_files"], 2)
        self.assertEqual((target / "archive" / "2026-12-06" / "a.fit").read_bytes(), b"fit-a")
        restored = sqlite3.connect(target / "data_hub.db")
        self.assertEqual(restored.execute("SELECT COUNT(*) FROM activities").fetchone()[0], 3)
        restored.close()
        self.assertEqual(self.db.read_bytes(), production_db)

    def test_restore_refuses_non_empty_target(self):
        self.run_backup()
        target = self.root / "full"
        target.mkdir()
        (target / "x").write_text("x")
        with self.assertRaises(backup.BackupError):
            backup.restore_to(target, self.dest, [self.db, self.archive])

    def test_restore_refuses_production_locations(self):
        self.run_backup()
        for bad in (self.root, self.archive, self.archive / "new", self.db.parent):
            with self.assertRaises(backup.BackupError):
                backup.restore_to(bad, self.dest, [self.db, self.archive])

    def test_restore_refuses_a_corrupt_backup(self):
        self.run_backup()
        copy = next((self.dest / "db").glob("data_hub-*.db"))
        copy.write_bytes(b"garbage" * 1000)
        with self.assertRaises(backup.BackupError):
            backup.restore_to(self.root / "r", self.dest, [self.db, self.archive])
        self.assertFalse((self.root / "r" / "data_hub.db").exists())

    def test_restore_a_chosen_day(self):
        self.run_backup()
        extra = sqlite3.connect(self.db)
        extra.execute("INSERT INTO activities(name) VALUES ('later')")
        extra.commit()
        extra.close()
        older = self.dest / "db" / "data_hub-2026-01-01.db"
        import shutil
        shutil.copy2(next(p for p in (self.dest / "db").glob("data_hub-2026-12*.db")), older)
        result = backup.restore_to(self.root / "r", self.dest, [self.db, self.archive], day="2026-01-01")
        self.assertEqual(result["restored_from"], "data_hub-2026-01-01.db")
        with self.assertRaises(backup.BackupError):
            backup.restore_to(self.root / "r2", self.dest, [self.db, self.archive], day="2020-01-01")

    def test_restore_with_no_backups(self):
        with self.assertRaises(backup.BackupError):
            backup.restore_to(self.root / "r", self.dest, [self.db, self.archive])


if __name__ == "__main__":
    unittest.main()
