import fs from "node:fs";
import os from "node:os";
import path from "node:path";

import { queryAll, queryOne } from "@/lib/db";

const rawRoot = path.join(process.cwd(), "raw", "garmin");
const inboxRoot = path.join(rawRoot, "inbox");
const failedRoot = path.join(rawRoot, "failed");
const pythonExecutable = "python";
const syncScript = path.join(process.cwd(), "run_sync.py");
const lastSyncPath = path.join(process.cwd(), "temp", "last_sync.json");
const syncAgentPath = path.join(
  os.homedir(),
  "Library",
  "LaunchAgents",
  "com.move2zero.sync.plist"
);

function countFitFiles(rootDir) {
  if (!fs.existsSync(rootDir)) {
    return 0;
  }

  let count = 0;
  for (const entry of fs.readdirSync(rootDir, { withFileTypes: true })) {
    const fullPath = path.join(rootDir, entry.name);
    if (entry.isDirectory()) {
      count += countFitFiles(fullPath);
    } else if (entry.isFile() && entry.name.toLowerCase().endsWith(".fit")) {
      count += 1;
    }
  }
  return count;
}

export function getRecentIngestionRuns() {
  return queryAll(
    `
      SELECT
        id,
        source_type,
        run_mode,
        started_at,
        completed_at,
        status,
        scanned_file_count,
        imported_count,
        skipped_count,
        failed_count,
        notes
      FROM ingestion_runs
      ORDER BY id DESC
      LIMIT 20
    `
  );
}

export function getRecentIngestionEvents() {
  return queryAll(
    `
      SELECT
        irf.id,
        irf.ingestion_run_id,
        irf.file_path,
        irf.file_hash,
        irf.event_type,
        irf.message,
        irf.created_at
      FROM ingestion_run_files irf
      ORDER BY irf.id DESC
      LIMIT 50
    `
  );
}

// Written by run_sync.py after every run, whether started by the button or the schedule.
function readLastSync() {
  try {
    return JSON.parse(fs.readFileSync(lastSyncPath, "utf8"));
  } catch {
    return null;
  }
}

// The key's expiry is copied from Garmin Connect into .env (GARMIN_KEY_EXPIRES=YYYY-MM-DD),
// since Garmin does not expose it through the API. Next.js loads .env for us.
function readKeyExpiry() {
  const raw = (process.env.GARMIN_KEY_EXPIRES ?? "").trim();
  if (!raw) {
    return null;
  }
  if (!/^\d{4}-\d{2}-\d{2}$/.test(raw) || Number.isNaN(Date.parse(raw))) {
    return { invalid: true, raw };
  }
  const endOfDay = new Date(`${raw}T23:59:59`);
  return {
    date: raw,
    daysLeft: Math.ceil((endOfDay.getTime() - Date.now()) / 86_400_000) - 1
  };
}

// Hourly sync means anything older than this is stale (a skipped hour or two is normal).
const STALE_AFTER_HOURS = 3;

export function freshness(lastSync) {
  const lastSuccess = lastSync?.last_success_at ?? (lastSync?.ok ? lastSync.finished_at : null);
  if (!lastSuccess) {
    return { lastSuccessAt: null, hoursSince: null, stale: true };
  }
  const hoursSince = (Date.now() - new Date(lastSuccess).getTime()) / 3_600_000;
  return { lastSuccessAt: lastSuccess, hoursSince, stale: hoursSince > STALE_AFTER_HOURS };
}

// Cheap status for the sync page: no parsing or hashing, just counts.
export function getSyncStatus() {
  return {
    lastSync: readLastSync(),
    scheduleInstalled: fs.existsSync(syncAgentPath),
    freshness: freshness(readLastSync()),
    keyExpiry: readKeyExpiry(),
    inboxPath: path.relative(process.cwd(), inboxRoot),
    failedPath: path.relative(process.cwd(), failedRoot),
    inboxCount: countFitFiles(inboxRoot),
    failedCount: countFitFiles(failedRoot),
    latestRun: queryOne(
      `
        SELECT id, status, started_at, completed_at, scanned_file_count,
               imported_count, skipped_count, failed_count
        FROM ingestion_runs
        WHERE run_mode = 'inbox'
        ORDER BY id DESC
        LIMIT 1
      `
    )
  };
}

// Backup health, judged the same way as backup.py describe_status: from the last good backup at read time, so a nightly job
// that never ran still shows as stale. The backup folder must also hold at least one dated database backup.
const BACKUP_STALE_AFTER_HOURS = 36;
const lastBackupPath = path.join(process.cwd(), "temp", "last_backup.json");

export function getBackupStatus() {
  let status = null;
  try {
    status = JSON.parse(fs.readFileSync(lastBackupPath, "utf8"));
  } catch {
    status = null;
  }
  const destination = process.env.CORRE_BACKUP_DIR || path.join(os.homedir(), "Backups", "corre-cortes");
  let filesPresent = false;
  try {
    filesPresent = fs
      .readdirSync(path.join(destination, "db"))
      .some((name) => /^data_hub-\d{4}-\d{2}-\d{2}\.db$/.test(name));
  } catch {
    filesPresent = false;
  }
  const lastSuccess = status?.last_success_at ?? null;
  const hoursSince = lastSuccess ? (Date.now() - new Date(lastSuccess).getTime()) / 3_600_000 : null;
  const offsite = !status?.offsite?.configured ? "not_configured" : status.offsite.ok ? "ok" : "failed";
  let state;
  let message;
  if (!status) {
    state = "never";
    message = "No backup has run yet.";
  } else if (hoursSince === null || hoursSince > BACKUP_STALE_AFTER_HOURS) {
    state = "stale";
    message =
      hoursSince === null
        ? "No successful backup is recorded."
        : `The last good backup was ${Math.round(hoursSince)} hours ago.`;
  } else if (!filesPresent) {
    state = "missing_files";
    message = "No database backup file was found in the backup folder.";
  } else if (status.ok === false) {
    state = "failed";
    message = `The last backup attempt failed: ${String(status.error ?? "unknown error").slice(0, 160)}`;
  } else if (offsite === "failed") {
    state = "offsite_failed";
    message = "The local backup is good but the off-machine copy failed.";
  } else {
    state = "ok";
    message = `Last good backup ${Math.round(hoursSince)} hours ago.`;
  }
  return {
    state,
    needsAttention: state !== "ok",
    message,
    lastSuccessAt: lastSuccess,
    hoursSince,
    offsite,
    destination,
    finishedAt: status?.finished_at ?? null
  };
}

export function getPythonExecutable() {
  return pythonExecutable;
}

export function getSyncScript() {
  return syncScript;
}
