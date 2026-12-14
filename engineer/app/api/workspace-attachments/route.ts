import { createHash } from "node:crypto";
import { NextRequest } from "next/server";
import { callLocalAgent, localRequest, localUser } from "../../lib/local-agent";
import { resolveWorkspace } from "../../lib/workspace-binding";
import { archiveWorkspaceAttachment } from "../../lib/workspace-catalog";
import { inputLimit, isDocumentAttachment, isTextFile } from "../../lib/workspace-files";

const maxBytes = 50_000_000;

export async function POST(request: NextRequest) {
  if (!localRequest(request)) return Response.json({ error: "请从本机工程工作台添加附件。" }, { status: 403 });
  const user = localUser(request);
  if (Number(request.headers.get("content-length")) > maxBytes + 100_000) {
    return user.reply({ error: "附件超过 50 MB。" }, 413);
  }
  try {
    const form = await request.formData();
    const file = form.get("file");
    const workspaceId = form.get("workspaceId");
    const thread = form.get("thread");
    const binding = form.get("binding");
    if (!(file instanceof File) || !file.size ||
        typeof workspaceId !== "string" || typeof thread !== "string") {
      return user.reply({ error: "附件或工作区参数无效。" }, 400);
    }
    const limit = /\.dwg$/i.test(file.name) ? maxBytes
      : isTextFile(file.name) ? inputLimit : isDocumentAttachment(file.name) ? 20_000_000 : 0;
    if (file.size > limit) return user.reply({ error: "附件格式不受支持或超过大小上限。" }, 400);
    const root = binding ? await resolveWorkspace(user.id, binding)
      : (await callLocalAgent("/preferences", { user_id: user.id, thread_id: thread }, request.signal)).data.conversationFolder;
    if (!root || createHash("sha256").update(root).digest("hex") !== workspaceId) {
      return user.reply({ error: "工作区已更换或不可用，请刷新文件列表后重试。" }, 409);
    }
    const result = await archiveWorkspaceAttachment(root, file.name, Buffer.from(await file.arrayBuffer()), !binding);
    return result ? user.reply(result, result.copied ? 201 : 200)
      : user.reply({ error: "文件名无效或无法定位当前工作区目录。" }, 400);
  } catch {
    return user.reply({ error: "附件无法保存到当前工作区，请检查目录权限和剩余空间。" }, 400);
  }
}
