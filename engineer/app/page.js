import Workspace from "./components/workspace";
import { cookies } from "next/headers";
import { cookieName, getConnections, publicSettings } from "./lib/connections";

export const dynamic = "force-dynamic";

export default async function Page({ searchParams }) {
  const id = (await cookies()).get(cookieName)?.value;
  const { tutorial } = await searchParams;
  return <Workspace initialSettings={publicSettings(getConnections(id))} loadPresets={Boolean(process.env.ENGINEER_AGENT_URL)}
    startTutorial={tutorial === "1"} />;
}
