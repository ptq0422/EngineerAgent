import { cookies } from "next/headers";
import { cookieName, getConnections, publicSettings } from "./lib/connections";
import WorkbenchHost from "./components/workbench-host";
import "./style.css";
import "./cad-studio.css";
import { layoutBootstrap } from "./lib/workbench-layout.mjs";

export const metadata = { title: "EngineerAgent · 工程成果工作台" };

// 在首帧前套用已保存的主题，避免浅色闪一下再变深。
const themeBootstrap = `try{if(localStorage.getItem("engineering-chat:theme")==="dark")document.documentElement.dataset.theme="dark"}catch(e){}`;

export default async function Layout({ children }) {
  const id = (await cookies()).get(cookieName)?.value;
  return <html lang="zh-CN" suppressHydrationWarning>
    <head><script dangerouslySetInnerHTML={{ __html: themeBootstrap + ";" + layoutBootstrap }} /></head>
    <body>
      <WorkbenchHost initialSettings={publicSettings(getConnections(id))} loadPresets={Boolean(process.env.ENGINEER_AGENT_URL)} />
      {children}
    </body>
  </html>;
}
