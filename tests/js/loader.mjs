// Resolves the Next "@/" alias for plain node, and swaps lib/db for a stub that reads the scratch database named in EVIDENCE_DB.
import { pathToFileURL } from "node:url";
import path from "node:path";

const root = path.resolve(import.meta.dirname, "..", "..");

export async function resolve(specifier, context, next) {
  if (specifier === "@/lib/db") return { url: pathToFileURL(path.join(root, "tests", "js", "db_stub.mjs")).href, shortCircuit: true };
  if (specifier.startsWith("@/")) return next(pathToFileURL(path.join(root, specifier.slice(2) + ".js")).href, context);
  return next(specifier, context);
}
