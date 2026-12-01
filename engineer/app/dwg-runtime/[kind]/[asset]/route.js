import { readFile } from "node:fs/promises";
import { join } from "node:path";

export async function GET(_request, { params }) {
  const { asset, kind } = await params;
  const js = asset === "libredwg-web.js";
  if (!(kind === "dist" && js || kind === "wasm" && (js || asset === "libredwg-web.wasm"))) {
    return new Response(null, { status: 404 });
  }
  const data = await readFile(join(process.cwd(), "node_modules", "@mlightcad", "libredwg-web",
    kind, asset));
  return new Response(data, { headers: {
    "Content-Type": js ? "text/javascript; charset=utf-8" : "application/wasm",
    "Cache-Control": "public, max-age=3600",
  } });
}
