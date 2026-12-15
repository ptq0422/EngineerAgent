"use client";

import { useEffect, useState } from "react";
import IconButton from "../ui/icon-button";

export default function CopyButton({ label, getText }) {
  const [feedback, setFeedback] = useState("");
  useEffect(() => {
    if (!feedback) return;
    const timer = setTimeout(() => setFeedback(""), 2200);
    return () => clearTimeout(timer);
  }, [feedback]);

  async function copy() {
    try {
      await navigator.clipboard.writeText(getText());
      setFeedback("已复制");
    } catch {
      setFeedback("请手动复制");
    }
  }
  return <span className="copy-action">
    <IconButton size="sm" icon={feedback === "已复制" ? "check" : "copy"} label={label} onClick={copy} />
    <span role="status">{feedback}</span>
  </span>;
}
