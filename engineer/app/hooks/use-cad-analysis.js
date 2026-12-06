"use client";

import { useEffect, useRef, useState } from "react";

/**
 * 图纸分析：把「分析结果 / 进行中 / 错误」与请求竞态收敛在一个 hook 内。
 * 切换图纸时自动清空上一次结果，过期响应不会覆盖新状态。
 */
export default function useCadAnalysis({ activeDwg, threadId, bindingId }) {
  const [analysis, setAnalysis] = useState(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const request = useRef(0);

  useEffect(() => {
    request.current += 1;
    setAnalysis(null);
    setError("");
    setBusy(false);
  }, [activeDwg?.kind, activeDwg?.id, activeDwg?.path]);

  async function analyze() {
    if (!activeDwg) return;
    const requestId = ++request.current;
    setBusy(true);
    setError("");
    try {
      const response = await fetch("/api/cad-analysis", {
        method: "POST",
        signal: AbortSignal.timeout(195_000),
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          threadId,
          source: activeDwg.kind === "workspace" ? activeDwg.path : activeDwg.id,
          binding: bindingId,
        }),
      });
      const result = await response.json();
      if (!response.ok) throw new Error(result.error || "图纸分析失败。");
      if (requestId === request.current) setAnalysis(result.analysis);
    } catch (caught) {
      if (requestId === request.current) {
        setError(caught.name === "TimeoutError"
          ? "图纸分析超过程序保护时限（195 秒），这不是对话设置。请确认 AutoCAD 已打开目标 DWG 且处于空闲状态后重试。"
          : caught.message || "图纸分析失败。");
      }
    } finally {
      if (requestId === request.current) setBusy(false);
    }
  }

  return { analysis, busy, error, analyze };
}
