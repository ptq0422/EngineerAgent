import { randomUUID } from "node:crypto";
import { readStoredConnections, writeStoredConnections } from "./connection-store";

export const cookieName = "engineering-connections";
const lifetime = 365 * 24 * 60 * 60;
const sessions = globalThis.engineeringConnections ??= new Map();
const openai = "https://api.openai.com/v1";
export function presetModel(profileId) {
  return typeof profileId === "string" && profileId.startsWith("preset/") ? profileId.slice(7) : undefined;
}

export function getConnections(id) {
  const stored = readStoredConnections(id);
  if (stored) return stored;
  const session = sessions.get(id);
  if (!(session?.expires > Date.now())) return {};
  writeStoredConnections(id, session.connections);
  sessions.delete(id);
  return session.connections;
}

export function modelProfiles(connections) {
  if (connections.models) return connections.models;
  return connections.model ? [{ ...connections.model, id: "legacy" }] : [];
}

export function saveConnection(id, mode, value, profileId) {
  const connections = { ...getConnections(id) };
  if (mode === "model") {
    const models = modelProfiles(connections);
    const index = models.findIndex(entry => entry.id === profileId);
    if (value && index < 0 && models.length >= 20) return null;
    profileId ||= randomUUID();
    connections.models = [...models];
    if (index >= 0) connections.models.splice(index, 1, ...(value ? [{ ...value, id: profileId }] : []));
    else if (value) connections.models.push({ ...value, id: profileId });
    if (!value && connections.analysisProfileId === profileId) delete connections.analysisProfileId;
    delete connections.model;
  } else if (mode === "analysis") {
    if (value) connections.analysisProfileId = value;
    else delete connections.analysisProfileId;
  } else if (value) connections.agent = value;
  else delete connections.agent;
  const token = readStoredConnections(id) ? id : randomUUID();
  writeStoredConnections(token, connections);
  return { token, maxAge: lifetime, settings: publicSettings(connections), profileId };
}

export function resolveConnection(connections, mode, profileId) {
  if (mode === "agent") return connections.agent ?? { url: process.env.ENGINEER_AGENT_URL || process.env.AGENT_URL, key: process.env.AGENT_API_KEY };
  if (profileId && profileId !== "default") return modelProfiles(connections).find(entry => entry.id === profileId);
  return { url: process.env.MODEL_BASE_URL || openai, name: process.env.MODEL_NAME, key: process.env.MODEL_API_KEY };
}

export function analysisModel(connections) {
  const id = connections.analysisProfileId;
  if (!id) return undefined;
  const preset = presetModel(id);
  if (preset) return preset;
  const model = resolveConnection(connections, "model", id);
  if (model?.name && model.key) return { url: model.url, name: model.name, key: model.key };
}

export function publicSettings(connections) {
  const model = resolveConnection(connections, "model");
  const agent = connections.agent;
  return {
    analysisProfileId: connections.analysisProfileId || "",
    modelDefaults: { url: openai, name: "" },
    defaultModel: model.name && model.key ? { id: "default", name: model.name } : null,
    models: modelProfiles(connections).map(({ id, name, url, key }) => ({ id, name, url, keySet: Boolean(key), override: true })),
    agent: { url: agent?.url || "", override: Boolean(agent), keySet: Boolean(agent?.key),
      ready: Boolean(resolveConnection(connections, "agent").url) },
  };
}
