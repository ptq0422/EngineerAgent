import { readFile } from "node:fs/promises";
import { resolve } from "node:path";
import { isId } from "../../../lib/wps-library";

export async function GET(request, { params }) {
  const { id } = await params;
  const host = request.headers.get("host") ?? "";
  if (!isId(id) || !/^(localhost|127\.0\.0\.1)(?::\d+)?$/.test(host)) {
    return new Response(null, { status: 404 });
  }
  try {
    const bytes = await readFile(resolve(".data", "cad", `${id}.dwg`));
    return new Response(bytes, { headers: {
      "Content-Type": "application/octet-stream",
      "Content-Disposition": `attachment; filename="drawing-${id}.dwg"`,
      "Cache-Control": "no-store",
    } });
  } catch (error) {
    return new Response(null, { status: error.code === "ENOENT" ? 404 : 500 });
  }
}
