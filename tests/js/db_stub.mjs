import { DatabaseSync } from "node:sqlite";

let database;
export function queryAll(sql, params = []) {
  database ||= new DatabaseSync(process.env.EVIDENCE_DB, { readOnly: true });
  return database.prepare(sql).all(...params);
}
export function queryOne(sql, params = []) {
  database ||= new DatabaseSync(process.env.EVIDENCE_DB, { readOnly: true });
  return database.prepare(sql).get(...params);
}
