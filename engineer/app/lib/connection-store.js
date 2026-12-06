import { createCipheriv, createDecipheriv, randomBytes, randomUUID } from "node:crypto";
import { mkdirSync, readFileSync, renameSync, rmSync, writeFileSync } from "node:fs";
import { join } from "node:path";

const directory = process.env.CONNECTION_DATA_DIR || join(process.cwd(), ".data", "connections");
const keyPath = join(directory, "storage.key");
const validId = /^[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}$/i;

function storageKey() {
  try { return readFileSync(keyPath); }
  catch (error) {
    if (error.code !== "ENOENT") throw error;
    try { writeFileSync(keyPath, randomBytes(32), { flag: "wx", mode: 0o600 }); }
    catch (error) { if (error.code !== "EEXIST") throw error; }
    return readFileSync(keyPath);
  }
}

export function readStoredConnections(id) {
  if (!validId.test(id ?? "")) return undefined;
  let encrypted;
  try { encrypted = readFileSync(join(directory, `${id}.enc`)); }
  catch (error) {
    if (error.code === "ENOENT") return undefined;
    throw error;
  }
  const cipher = createDecipheriv("aes-256-gcm", readFileSync(keyPath), encrypted.subarray(0, 12));
  cipher.setAAD(Buffer.from(id));
  cipher.setAuthTag(encrypted.subarray(12, 28));
  return JSON.parse(Buffer.concat([cipher.update(encrypted.subarray(28)), cipher.final()]).toString("utf8"));
}

export function writeStoredConnections(id, connections) {
  mkdirSync(directory, { recursive: true, mode: 0o700 });
  const iv = randomBytes(12);
  const cipher = createCipheriv("aes-256-gcm", storageKey(), iv);
  cipher.setAAD(Buffer.from(id));
  const data = Buffer.concat([cipher.update(JSON.stringify(connections)), cipher.final()]);
  const pending = join(directory, `${randomUUID()}.tmp`);
  try {
    writeFileSync(pending, Buffer.concat([iv, cipher.getAuthTag(), data]), { flag: "wx", mode: 0o600 });
    renameSync(pending, join(directory, `${id}.enc`));
  } finally {
    rmSync(pending, { force: true });
  }
}
