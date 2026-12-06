import { mkdir, writeFile } from "node:fs/promises";
import { randomUUID } from "node:crypto";
import { resolve } from "node:path";
import { localRequest, localUser } from "../../lib/local-agent";

const maxBytes = 50_000_000;
const respond = (data, status = 200) => Response.json(data, {
  status, headers: { "Cache-Control": "no-store" },
});

export async function POST(request) {
  if (!localRequest(request)) return respond({ error: "请从本机工程工作台导入 DWG。" }, 403);
  try {
    const form = await request.formData();
    const file = form.get("file");
    if (!(file instanceof File) || !file.name.toLowerCase().endsWith(".dwg") || !file.size || file.size > maxBytes) {
      return respond({ error: "请选择不超过 50 MB 的 DWG 文件。" }, 400);
    }
    const bytes = Buffer.from(await file.arrayBuffer());
    if (!/^AC10\d{2}$/.test(bytes.toString("ascii", 0, 6))) {
      return respond({ error: "文件缺少有效的 AutoCAD DWG 标记。" }, 400);
    }
    const id = randomUUID();
    const directory = resolve(".data", "cad");
    await mkdir(directory, { recursive: true });
    await writeFile(resolve(directory, `${id}.dwg`), bytes, { flag: "wx" });
    return localUser(request).reply({ id, name: file.name }, 201);
  } catch {
    return respond({ error: "DWG 导入失败，请检查文件后重试。" }, 500);
  }
}
