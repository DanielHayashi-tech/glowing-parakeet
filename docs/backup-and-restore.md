# Backup and restore

Local nightly backup of the database and the Garmin FIT archive. Implemented in `backup.py`,
scheduled by `scripts/install_backup_schedule.sh`, tested in `tests/test_backup.py`.

## What it does

- **Database:** SQLite's online backup API snapshots `data_hub.db` (consistent even while the hourly sync writes).
  The copy is written to a temporary file, checked with `PRAGMA integrity_check` and a row-count read, and only then moved
  to `db/data_hub-YYYY-MM-DD.db`. A failed check never replaces a good backup. A second run on the same day replaces that day's file.
- **Retention:** the newest 14 dated database backups are kept. Only files named `data_hub-YYYY-MM-DD.db` inside the backup
  folder's `db/` are ever deleted. Nothing is removed unless the new backup has just passed its check.
- **Archive:** `raw/garmin/archive/**/*.fit` is mirrored into `archive/`. A file is copied only if it is new or changed
  (size or modified time), so a normal night copies a handful of files. Files that disappear from the source are not deleted from
  the mirror. Symlinks, hidden files and non-FIT files are skipped.
- **Never backed up:** `.env`, the Garmin key, the tunnel profile and key, logs. Only the database file and `.fit` files are read.
- **Schedule:** a launchd agent (`com.move2zero.backup`) runs daily at 03:15. If the Mac is asleep, launchd runs it on the next wake.
- **Where:** `~/Backups/corre-cortes` (folder mode 700). Override with `CORRE_BACKUP_DIR`. Folders under OneDrive are refused:
  this is personal data and must never go to employer storage.
- **Size:** about 470 MB now (one database copy plus the archive). A full 14 days is roughly 14 x 335 MB plus the archive, about 5 GB.
  The Mac's disk was 94% full when this was set up, so watch free space.

Existing milestone backups in `temp/*.bak` are not read, changed or deleted by this process.

## Commands

```bash
scripts/install_backup_schedule.sh             # install the nightly schedule
scripts/install_backup_schedule.sh --run-now   # run one backup now
scripts/install_backup_schedule.sh --status    # agent loaded? last result?
scripts/install_backup_schedule.sh --uninstall # remove the schedule (backups are kept)

python backup.py                  # back up now
python backup.py --status         # last result; exit code 1 if it failed or is more than 36 h old
python backup.py --verify         # integrity-check the newest database backup, hash-compare the whole archive mirror
python backup.py --restore-to DIR # rebuild into an empty folder
```

Log: `~/Library/Logs/corre-cortes-backup.log`. Result: `temp/last_backup.json` (and a copy in the backup folder).

## Tracking failures

Every run writes a result: success or the error, last success time, database file and row counts, archive counts, and the
off-machine result. A failure shows a macOS notification (repeats are limited to once per 12 hours). A good local backup whose
off-machine copy failed also notifies, as a warning. `--status` exits 1 when the last attempt failed or no success is
newer than 36 hours, so it can feed a check later. The dashboard (home page banner when attention is needed, Backups card on `/ingestion`) and `get_training_context` (`freshness.backup`, with a note for ChatGPT
to tell the athlete) show backup health. Staleness is judged at read time from the last good backup (over 36 hours), so a nightly job that never ran
is still caught, and a status that says success but has no backup file in the folder is reported as `missing_files`. States: ok, never, stale,
failed, missing_files, offsite_failed. Notification behavior is unchanged (failures only, rate limited).

## Restore procedure

Restoring never overwrites production. It builds a copy in an empty folder, which you inspect and then swap in by hand.

1. Stop the writers so nothing changes the database while you swap:
   `scripts/install_sync_schedule.sh --uninstall` (reinstall it at the end). Quit the dashboard and MCP server if running.
2. Restore into a new folder:
   `python backup.py --restore-to ~/restore-corre-cortes`
   It verifies the newest backup, copies it, verifies the copy, and copies the archive mirror. It refuses a non-empty folder
   and refuses any folder at or around the live `data_hub.db` or `raw/garmin/archive`.
   To use an older day: add `--day YYYY-MM-DD`.
3. Check the result: `sqlite3 ~/restore-corre-cortes/data_hub.db "pragma integrity_check; select count(*) from activities;"`
4. Swap in: move the current `data_hub.db` aside (keep it until you are sure), copy the restored `data_hub.db` into the repo,
   and copy `archive/` over `raw/garmin/archive/` if the archive was lost.
5. Reinstall the sync schedule, run `python run_sync.py`, then `python validate_garmin.py`. The sync fills any gap since the backup
   (Garmin re-serves recent history).
6. Secrets are not in the backup. After a full machine loss, recreate `.env` (Garmin key) and the tunnel profile
   (`~/.config/tunnel-client`) from their original sources.

Restore was rehearsed on 2026-12-07 into a temporary folder: integrity ok, every table count equal to production (651 activities,
4,167 laps, 1,706,746 samples, 612 wellness days), all 652 FIT files identical by hash. The temporary folder was deleted.

## Off-machine copy (not configured)

A local backup does not protect against losing the disk or the Mac. The design leaves one hook:

```bash
export CORRE_BACKUP_OFFSITE_COMMAND="rclone sync $HOME/Backups/corre-cortes personal-remote:corre-cortes"
```

After each good local backup, `backup.py` runs that command (split safely, no shell) with `CORRE_BACKUP_DIR` in its environment.
A failure is recorded and notified separately and never turns a good local backup into a failure. To make a launchd run use it,
set the variable in the agent's plist `EnvironmentVariables`. Destination choices (an external drive, a personal cloud account,
an encrypted copy) are still open. The backup holds health data, so encrypt it if it leaves the Mac, and never use the NODA OneDrive.
