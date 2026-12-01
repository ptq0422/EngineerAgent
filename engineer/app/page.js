import Workspace from "./workspace";
import { cookies } from "next/headers";
import { cookieName, getConnections, publicSettings } from "./connections";

export const dynamic = "force-dynamic";

export default async function Page() {
  const id = (await cookies()).get(cookieName)?.value;
  return <Workspace initialSettings={publicSettings(getConnections(id))} />;
}
