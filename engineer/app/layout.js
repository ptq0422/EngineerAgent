import "./style.css";

export const metadata = { title: "工程成果工作台" };

// 在首帧前套用已保存的主题，避免浅色闪一下再变深。
const themeBootstrap = `try{if(localStorage.getItem("engineering-chat:theme")==="dark")document.documentElement.dataset.theme="dark"}catch(e){}`;

export default function Layout({ children }) {
  return <html lang="zh-CN" suppressHydrationWarning>
    <head><script dangerouslySetInnerHTML={{ __html: themeBootstrap }} /></head>
    <body>{children}</body>
  </html>;
}
