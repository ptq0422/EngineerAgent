import { readFile } from "node:fs/promises";
import path from "node:path";
import { localRequest } from "../../lib/local-agent";

export async function GET(request) {
  if (!localRequest(request)) return new Response(null, { status: 403 });
  const data = await readFile(path.join(process.cwd(), "app/api/parameter-sample/XS-842.xlsx"));
  return new Response(data, {
    headers: { "Content-Type": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet" },
  });
}
