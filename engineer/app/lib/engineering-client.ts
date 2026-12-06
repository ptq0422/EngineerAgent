export async function engineering(query = "", body?: FormData | Record<string, unknown>) {
  const response = await fetch("/api/engineering" + query, body instanceof FormData ? { method: "POST", body } :
    body ? { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) } : { cache: "no-store" });
  const data = await response.json();
  if (!response.ok) throw new Error(data.error || "操作失败。");
  return data;
}
