// 验收读取的前端入口：POST 到本机 Next 路由，再转本地智能体的 COM 通路。
export async function readSolidWorks(path, body, signal) {
  const response = await fetch("/api/solidworks", {
    method: "POST", headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ path, ...body }), signal,
  });
  const data = await response.json().catch(() => null);
  if (!response.ok || !data) throw new Error(data?.error || "SolidWorks 验收读取失败。");
  return data;
}

export const isAssembly = path => /\.sldasm$/i.test(path || "");