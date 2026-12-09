#!/usr/bin/env python
"""Local backup of the Corre Cortes database and Garmin FIT archive.

    python backup.py                         # back up now (what the nightly job runs)
    python backup.py --notify                # same, plus a macOS notification on failure
    python backup.py --status                # last result, and whether it is overdue
    python backup.py --verify                # re-check the newest database backup and the archive mirror
    python backup.py --restore-to DIR        # rebuild a copy into an EMPTY directory (never touches production)

What it does, in order:
  1. Snapshot data_hub.db with SQLite's online backup API (consistent even while the hourly sync writes),
     into a temporary file, run PRAGMA integrity_check on the copy, and only then move it into place
     as db/data_hub-YYYY-MM-DD.db. A failed check never replaces a good backup.
  2. Keep the newest 14 daily database backups. Only files with that exact name pattern are ever removed.
  3. Mirror raw/garmin/archive/*.fit: copy a file only if it is new or changed, never delete from the mirror.
  4. Optionally run an off-machine hook (see CORRE_BACKUP_OFFSITE_COMMAND).
  5. Record the result in temp/last_backup.json (and a copy in the backup folder).

Never copied: .env, API keys, the tunnel profile, or anything else. Only the database file and *.fit files are read.
Standard library only.

Settings (environment):
  CORRE_BACKUP_DIR               destination folder (default ~/Backups/corre-cortes). Folders inside a OneDrive
                                 work account are refused.
  CORRE_BACKUP_OFFSITE_COMMAND   optional command run after a good local backup, for an off-machine copy. It receives
                                 CORRE_BACKUP_DIR in its environment and is not run through a shell. Not set by default.
"""

import argparse
import fcntl
import hashlib
import json
import os
import re
import shlex
import shutil
import sqlite3
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

REPO = Path(__file__).resolve().parent
DEFAULT_DEST = Path.home() / "Backups" / "corre-cortes"
DB_NAME = "data_hub.db"
KEEP_DAILY = 14
OVERDUE_HOURS = 36
BACKUP_NAME = re.compile(r"^data_hub-(\d{4}-\d{2}-\d{2})\.db$")
FORBIDDEN_DEST_PARTS = ("onedrive",)  # employer storage must never receive personal data
STATUS_REPEAT_NOTIFY_HOURS = 12


class BackupError(Exception):
    pass


# ---------- paths and safety ----------

def check_destination(dest, forbidden=FORBIDDEN_DEST_PARTS):
    resolved = Path(dest).expanduser().resolve()
    lowered = str(resolved).lower()
    if any(part in lowered for part in forbidden):
        raise BackupError(f"Refusing to back up into {resolved}: OneDrive is not an allowed destination.")
    return resolved


def sha256(path):
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def atomic_copy(source, target):
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_name(target.name + ".part")
    shutil.copy2(source, temporary)
    os.replace(temporary, target)


# ---------- database snapshot ----------

def table_count(connection, table):
    return connection.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]


def snapshot_database(source_db, target):
    """Online backup of source_db into target (a new file). Returns row counts of what was copied."""
    source = sqlite3.connect(f"file:{source_db}?mode=ro", uri=True, timeout=60)
    try:
        destination = sqlite3.connect(target)
        try:
            source.backup(destination, pages=1024, sleep=0.05)
        finally:
            destination.close()
    finally:
        source.close()


def verify_database(path, require_tables=("activities", "wellness_daily")):
    """Integrity check on a backup file. Returns its row counts; raises BackupError if it is not sound."""
    if not Path(path).exists():
        raise BackupError(f"Backup file is missing: {path}")
    try:
        connection = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    except sqlite3.Error as problem:
        raise BackupError(f"Cannot open backup {path}: {problem}")
    try:
        try:
            result = connection.execute("PRAGMA integrity_check").fetchall()
        except sqlite3.DatabaseError as problem:
            raise BackupError(f"Integrity check could not run on {path}: {problem}")
        if result != [("ok",)]:
            raise BackupError(f"Integrity check failed on {path}: {result[:3]}")
        counts = {}
        for table in require_tables:
            try:
                counts[table] = table_count(connection, table)
            except sqlite3.DatabaseError:
                raise BackupError(f"Backup {path} has no table {table}")
        return counts
    finally:
        connection.close()


def backup_database(source_db, dest, today):
    """Snapshot, verify, then move into place. Returns (path, counts)."""
    db_dir = dest / "db"
    db_dir.mkdir(parents=True, exist_ok=True)
    final = db_dir / f"data_hub-{today.isoformat()}.db"
    temporary = db_dir / f".data_hub-{today.isoformat()}.db.part"
    temporary.unlink(missing_ok=True)
    try:
        snapshot_database(source_db, temporary)
        counts = verify_database(temporary)
    except Exception:
        temporary.unlink(missing_ok=True)
        raise
    os.replace(temporary, final)
    return final, counts


def apply_retention(dest, keep=KEEP_DAILY):
    """Delete all but the newest `keep` dated backups. Anything else in the folder is left alone."""
    db_dir = dest / "db"
    dated = sorted((p for p in db_dir.glob("data_hub-*.db") if BACKUP_NAME.match(p.name)), key=lambda p: p.name)
    removed = []
    for old in dated[:-keep] if len(dated) > keep else []:
        old.unlink()
        removed.append(old.name)
    return removed


# ---------- archive mirror ----------

def archive_files(archive_dir):
    """Regular *.fit files only (no links, no hidden files, nothing else), as paths relative to archive_dir."""
    found = []
    for path in sorted(Path(archive_dir).rglob("*.fit")):
        if path.is_symlink() or not path.is_file() or path.name.startswith("."):
            continue
        found.append(path.relative_to(archive_dir))
    return found


def mirror_archive(archive_dir, dest):
    """Copy new or changed FIT files into dest/archive. Existing mirror files are never deleted."""
    mirror = dest / "archive"
    copied = unchanged = 0
    copied_bytes = 0
    source_names = set()
    for relative in archive_files(archive_dir):
        source = Path(archive_dir) / relative
        target = mirror / relative
        source_names.add(relative)
        stat = source.stat()
        if target.exists():
            existing = target.stat()
            if existing.st_size == stat.st_size and int(existing.st_mtime) == int(stat.st_mtime):
                unchanged += 1
                continue
        atomic_copy(source, target)
        if target.stat().st_size != stat.st_size:
            raise BackupError(f"Size mismatch after copying {relative}")
        copied += 1
        copied_bytes += stat.st_size
    mirror_names = {p.relative_to(mirror) for p in mirror.rglob("*.fit")} if mirror.exists() else set()
    return {"source_files": len(source_names), "copied": copied, "unchanged": unchanged,
            "copied_bytes": copied_bytes, "only_in_mirror": len(mirror_names - source_names)}


def verify_archive(archive_dir, dest, full=True):
    """Every source FIT file exists in the mirror with the same size (and the same hash when full)."""
    mirror = dest / "archive"
    problems = []
    for relative in archive_files(archive_dir):
        source, target = Path(archive_dir) / relative, mirror / relative
        if not target.exists():
            problems.append(f"missing: {relative}")
        elif source.stat().st_size != target.stat().st_size:
            problems.append(f"size differs: {relative}")
        elif full and sha256(source) != sha256(target):
            problems.append(f"content differs: {relative}")
    return problems


# ---------- off-machine hook ----------

def run_offsite(dest, command=None, runner=subprocess.run):
    command = command if command is not None else os.environ.get("CORRE_BACKUP_OFFSITE_COMMAND", "").strip()
    if not command:
        return {"configured": False}
    environment = dict(os.environ, CORRE_BACKUP_DIR=str(dest))
    try:
        completed = runner(shlex.split(command), env=environment, capture_output=True, text=True, timeout=3600)
    except (OSError, subprocess.TimeoutExpired) as problem:
        return {"configured": True, "ok": False, "message": f"{type(problem).__name__}: {problem}"}
    if completed.returncode != 0:
        tail = (completed.stderr or completed.stdout or "").strip().splitlines()[-1:] or [""]
        return {"configured": True, "ok": False, "message": f"exit {completed.returncode}: {tail[0][:200]}"}
    return {"configured": True, "ok": True}


# ---------- status and notification ----------

def notify(title, message):
    escaped = message.replace("\\", "\\\\").replace('"', '\\"')
    escaped_title = title.replace("\\", "\\\\").replace('"', '\\"')
    subprocess.run(["osascript", "-e", f'display notification "{escaped}" with title "{escaped_title}"'],
                   capture_output=True, check=False)


def read_status(path):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def write_status(status, paths):
    for path in paths:
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_name(path.name + ".part")
        temporary.write_text(json.dumps(status, indent=2), encoding="utf-8")
        os.replace(temporary, path)


def overdue(status, now, hours=OVERDUE_HOURS):
    last = status.get("last_success_at")
    if not last:
        return True
    return now - datetime.fromisoformat(last) > timedelta(hours=hours)


def describe_status(status, now, dest=None, hours=OVERDUE_HOURS):
    """One plain summary of backup health, used by the dashboard, get_training_context and --status.

    Staleness is judged from the last good backup at read time, so a Mac that never ran the nightly job still shows as stale.
    If `dest` is given, the newest database backup must also exist there (a deleted or unplugged folder is caught).
    """
    status = status or {}
    last_success = status.get("last_success_at")
    hours_since = None
    if last_success:
        hours_since = round((now - datetime.fromisoformat(last_success)).total_seconds() / 3600, 1)
    offsite = status.get("offsite") or {}
    offsite_state = "not_configured" if not offsite.get("configured") else ("ok" if offsite.get("ok") else "failed")
    files_present = True
    if dest is not None:
        files_present = any(BACKUP_NAME.match(p.name) for p in (Path(dest) / "db").glob("data_hub-*.db"))
    if not status:
        state, message = "never", "No backup has run yet."
    elif last_success is None or hours_since > hours:
        state = "stale"
        message = ("No successful backup is recorded." if last_success is None
                   else f"The last good backup was {hours_since:.0f} hours ago (over {hours}).")
    elif not files_present:
        state, message = "missing_files", "The backup status looks fine but no database backup file was found in the backup folder."
    elif status.get("ok") is False:
        state, message = "failed", f"The last backup attempt failed: {str(status.get('error', 'unknown error'))[:160]}"
    elif offsite_state == "failed":
        state, message = "offsite_failed", "The local backup is good but the off-machine copy failed."
    else:
        state, message = "ok", f"Last good backup {hours_since:.0f} hours ago."
    return {"state": state, "needs_attention": state != "ok", "last_success_at": last_success, "hours_since_success": hours_since,
            "last_attempt_ok": status.get("ok"), "offsite": offsite_state, "message": message}


# ---------- run ----------

def run_backup(source_db, archive_dir, dest, now, previous=None, offsite=run_offsite):
    """One full backup. Returns the status dict; never raises (a failure is recorded in the status)."""
    previous = previous or {}
    status = {"started_at": now.isoformat(), "ok": False, "destination": str(dest),
              "last_success_at": previous.get("last_success_at"),
              "failure_notified_at": previous.get("failure_notified_at")}
    try:
        dest = check_destination(dest)
        dest.mkdir(parents=True, exist_ok=True)
        os.chmod(dest, 0o700)  # personal health data: owner only
        lock_file = open(dest / ".lock", "w")
        try:
            fcntl.flock(lock_file, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            lock_file.close()
            raise BackupError("Another backup is already running.")
        try:
            path, counts = backup_database(source_db, dest, now.astimezone().date())
            status["database"] = {"file": path.name, "bytes": path.stat().st_size, "integrity": "ok", "rows": counts}
            status["retention_removed"] = apply_retention(dest)
            status["archive"] = mirror_archive(archive_dir, dest)
            problems = verify_archive(archive_dir, dest, full=False)
            if problems:
                raise BackupError(f"Archive mirror incomplete: {problems[:3]}")
            status["offsite"] = offsite(dest)
            status["ok"] = True
            status["last_success_at"] = datetime.now(timezone.utc).isoformat()
            if status["offsite"].get("configured") and not status["offsite"].get("ok"):
                status["warning"] = "Local backup is good, but the off-machine copy failed: " + status["offsite"]["message"]
        finally:
            lock_file.close()
    except Exception as problem:  # any failure is reported, never silent
        status["error"] = f"{type(problem).__name__}: {problem}"
    status["finished_at"] = datetime.now(timezone.utc).isoformat()
    return status


def notification_for(status, previous, now):
    """(title, message) when someone should be told, else None. Repeated failures are rate-limited."""
    if status["ok"] and not status.get("warning"):
        return None
    last = previous.get("failure_notified_at")
    if last and now - datetime.fromisoformat(last) < timedelta(hours=STATUS_REPEAT_NOTIFY_HOURS):
        return None
    if not status["ok"]:
        return ("Corre Cortes backup failed", status.get("error", "Unknown error")[:200])
    return ("Corre Cortes off-machine backup failed", status["warning"][:200])


# ---------- restore ----------

def restore_to(target, dest, production_paths, day=None):
    """Copy the newest database backup (or the one for `day`, YYYY-MM-DD) and the archive mirror into an empty directory. Production is never touched."""
    target = Path(target).expanduser().resolve()
    for production in production_paths:
        production = Path(production).resolve()
        if target == production or production in target.parents or target in production.parents:
            raise BackupError(f"Refusing to restore into or around production data: {production}")
    if target.exists() and any(target.iterdir()):
        raise BackupError(f"{target} is not empty. Restore only into a new or empty folder.")
    backups = sorted((p for p in (dest / "db").glob("data_hub-*.db") if BACKUP_NAME.match(p.name)), key=lambda p: p.name)
    if not backups:
        raise BackupError(f"No database backups found in {dest / 'db'}")
    if day:
        backups = [p for p in backups if p.name == f"data_hub-{day}.db"]
        if not backups:
            raise BackupError(f"No database backup for {day}")
    newest = backups[-1]
    counts = verify_database(newest)
    target.mkdir(parents=True, exist_ok=True)
    shutil.copy2(newest, target / DB_NAME)
    restored_counts = verify_database(target / DB_NAME)
    if restored_counts != counts:
        raise BackupError("Restored database does not match the backup it came from.")
    files = 0
    mirror = dest / "archive"
    for path in sorted(mirror.rglob("*.fit")) if mirror.exists() else []:
        copy_to = target / "archive" / path.relative_to(mirror)
        copy_to.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, copy_to)
        files += 1
    return {"restored_from": newest.name, "database_rows": restored_counts, "archive_files": files, "target": str(target)}


# ---------- command line ----------

def parse_args():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--dest", help="Backup folder (default: $CORRE_BACKUP_DIR or ~/Backups/corre-cortes)")
    parser.add_argument("--notify", action="store_true", help="macOS notification on failure")
    parser.add_argument("--status", action="store_true", help="Show the last result; exit 1 if failed or overdue")
    parser.add_argument("--verify", action="store_true", help="Re-check the newest database backup and the whole archive mirror")
    parser.add_argument("--restore-to", metavar="DIR", help="Restore into an empty directory")
    parser.add_argument("--day", metavar="YYYY-MM-DD", help="With --restore-to: use that day's database backup instead of the newest")
    return parser.parse_args()


def main():
    args = parse_args()
    os.chdir(REPO)
    dest = check_destination(args.dest or os.environ.get("CORRE_BACKUP_DIR") or DEFAULT_DEST)
    status_paths = [REPO / "temp" / "last_backup.json", dest / "last_backup.json"]
    previous = read_status(status_paths[0])
    now = datetime.now(timezone.utc)

    if args.status:
        summary = describe_status(previous, now, dest)
        print(f"state: {summary['state']}  ({summary['message']})")
        print(f"last attempt: {previous.get('finished_at')}  ok={previous.get('ok')}")
        print(f"last success: {previous.get('last_success_at')}")
        print(f"off-machine copy: {summary['offsite'].replace('_', ' ')}")
        return 1 if summary["needs_attention"] and summary["state"] != "offsite_failed" else 0

    if args.verify:
        backups = sorted((p for p in (dest / "db").glob("data_hub-*.db") if BACKUP_NAME.match(p.name)), key=lambda p: p.name)
        if not backups:
            print("No database backups found.")
            return 1
        try:
            counts = verify_database(backups[-1])
        except BackupError as problem:
            print(f"FAIL {problem}")
            return 1
        problems = verify_archive("raw/garmin/archive", dest, full=True)
        print(f"database {backups[-1].name}: integrity ok, rows {counts}")
        print(f"archive mirror: {'complete and identical' if not problems else str(len(problems)) + ' problem(s): ' + '; '.join(problems[:3])}")
        return 1 if problems else 0

    if args.restore_to:
        try:
            result = restore_to(args.restore_to, dest, [REPO / DB_NAME, REPO / "raw" / "garmin" / "archive"], args.day)
        except BackupError as problem:
            print(f"Restore refused: {problem}")
            return 1
        print(json.dumps(result, indent=2))
        return 0

    status = run_backup(REPO / DB_NAME, REPO / "raw" / "garmin" / "archive", dest, now, previous)
    note = notification_for(status, previous, now) if args.notify else None
    if note:
        notify(*note)
        status["failure_notified_at"] = now.isoformat()
    write_status(status, status_paths if dest.exists() else status_paths[:1])
    if status["ok"]:
        db = status["database"]
        archive = status["archive"]
        print(f"Backup ok: {db['file']} ({db['bytes'] // 1_000_000} MB, integrity ok); archive {archive['source_files']} files, "
              f"{archive['copied']} copied, {archive['unchanged']} unchanged; removed {len(status['retention_removed'])} old backup(s).")
        if status.get("warning"):
            print(f"WARNING: {status['warning']}")
        return 0
    print(f"Backup FAILED: {status['error']}", file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
