import Workspace from "./components/workspace";
import { cookies } from "next/headers";
import { cookieName, getConnections, publicSettings } from "./lib/connections";

export const dynamic = "force-dynamic";

export default async function Page() {
  const id = (await cookies()).get(cookieName)?.value;
  return <Workspace initialSettings={publicSettings(getConnections(id))} loadPresets={Boolean(process.env.ENGINEER_AGENT_URL)} />;
}
