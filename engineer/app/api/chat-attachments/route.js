import { callLocalAgent, localRequest, localUser } from "../../lib/local-agent";

const maxBase64Length = 27_000_000;

export async function POST(request) {
  if (!localRequest(request)) return Response.json({ error: "请从本机工程工作台添加附件。" }, { status: 403 });
  const user = localUser(request);
  try {
    if (Number(request.headers.get("content-length")) > maxBase64Length + 200_000) {
      return user.reply({ error: "文档附件上限为 20 MB。" }, 413);
    }
    const body = await request.json();
    if (typeof body?.name !== "string" || body.name.length > 120 ||
        typeof body?.contentBase64 !== "string" || body.contentBase64.length > maxBase64Length) {
      return user.reply({ error: "附件请求无效或超过 20 MB。" }, 400);
    }
    const result = await callLocalAgent("/chat-attachment", {
      user_id: user.id,
      for_review: body.forReview === true,
      name: body.name,
      content_base64: body.contentBase64,
    }, request.signal);
    return user.reply(result.data, result.status);
  } catch {
    return user.reply({ error: "附件解析失败，请检查本地服务后重试。" }, 400);
  }
}
