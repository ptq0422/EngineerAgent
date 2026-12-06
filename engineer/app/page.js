import Workspace from "./components/workspace";
import { cookies } from "next/headers";
import { cookieName, getConnections, publicSettings } from "./lib/connections";

export const dynamic = "force-dynamic";

export default async function Page() {
  const id = (await cookies()).get(cookieName)?.value;
  const agent = process.env.ENGINEER_AGENT_URL;
  const health = agent ? await fetch(new URL("/health", agent), { cache: "no-store", signal: AbortSignal.timeout(3000) })
    .then(response => response.ok ? response.json() : null).catch(() => null) : null;
  const presets = Array.isArray(health?.models) ? health.models.filter(name => typeof name === "string") : [];
  return <Workspace initialSettings={{ ...publicSettings(getConnections(id)), presets, preferredPreset: health?.model }} />;
}
