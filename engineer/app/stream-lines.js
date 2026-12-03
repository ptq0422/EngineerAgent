export async function* streamLines(body) {
  const reader = body.pipeThrough(new TextDecoderStream()).getReader();
  let pending = "";
  try {
    while (true) {
      const { value, done } = await reader.read();
      if (done) break;
      pending += value;
      const lines = pending.split("\n");
      pending = lines.pop();
      for (const line of lines) if (line.trim()) yield line.trim();
    }
    if (pending.trim()) yield pending.trim();
  } finally {
    await reader.cancel().catch(() => {});
  }
}
