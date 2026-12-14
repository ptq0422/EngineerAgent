"use client";

import { useState } from "react";
import Markdown from "react-markdown";
import remarkGfm from "remark-gfm";
import Button from "../ui/button";

function CodeBlock({ children }) {
  const [copyState, setCopyState] = useState("");
  const language = /^language-(.+)$/.exec(children?.props?.className || "")?.[1];
  const code = children?.props?.children;

  async function copy() {
    try {
      await navigator.clipboard.writeText(code.replace(/\n$/, ""));
      setCopyState("已复制");
    } catch {
      setCopyState("请选中代码后手动复制");
    }
  }

  return <div className="markdown-code-block">
    <div className="markdown-code-bar">
      <span>{language || "代码"}</span>
      {typeof code === "string" && <Button size="sm" variant="ghost" onClick={() => void copy()}>复制代码</Button>}
      {copyState && <span className="markdown-copy-status" role="status">{copyState}</span>}
    </div>
    <pre tabIndex={0} aria-label={language ? language + " 代码" : "代码"}>{children}</pre>
  </div>;
}

function removeEmptyLists() {
  function prune(node) {
    if (!node.children) return;
    for (const child of node.children) prune(child);
    node.children = node.children.filter(child =>
      !["list", "listItem"].includes(child.type) || child.children.length > 0);
  }
  return prune;
}

// Repair Markdown soft breaks before punctuation without touching code, URLs or math.
function joinPunctuation() {
  const leading = /^[\s]*([。，、！？；：）】》”’…]+)/u;
  function visit(node) {
    if (!node.children) return;
    const children = [];
    for (const child of node.children) {
      visit(child);
      if (child.type === "text") {
        child.value = child.value.replace(/[ \t]*\n[ \t]*(?=[。，、！？；：）】》”’…])/gu, "");
        if (leading.test(child.value) && children.at(-1)?.type === "break") children.pop();
      }
      const previous = children.at(-1);
      const first = child.type === "paragraph" && child.children[0];
      const match = first?.type === "text" && first.value.match(leading);
      if (match && previous?.type === "paragraph") {
        previous.children.push({type: "text", value: match[1]});
        first.value = first.value.slice(match[0].length).trimStart();
        if (!first.value && child.children.length === 1) continue;
      }
      children.push(child);
    }
    node.children = children;
  }
  return visit;
}

function Emphasis({ children }) {
  const match = typeof children === "string" && children.match(/^(.+) · (通过|未通过|未确认|未完成)$/);
  if (!match) return <strong>{children}</strong>;
  const tone = match[2] === "通过" ? "pass" : match[2] === "未通过" ? "fail" : "unknown";
  return <strong className="check-heading">{match[1]} <span className={"check-flag " + tone}>{match[2]}</span></strong>;
}

const components = {
  strong: Emphasis,
  pre: ({ children }) => <CodeBlock>{children}</CodeBlock>,
  table: ({ node, ...props }) => <div className="markdown-table-scroll" role="region" aria-label="消息表格" tabIndex={0}><table {...props} /></div>,
  a: ({ node, ...props }) => <a {...props} target="_blank" rel="noopener noreferrer" />,
  img: ({ alt }) => alt ? <span>{alt}</span> : null,
};

export const markdownParts = { Text: MarkdownText };

function MarkdownText({ text }) {
  return <div lang="zh-CN" className="message-markdown"><Markdown remarkPlugins={[remarkGfm, removeEmptyLists, joinPunctuation]} components={components} skipHtml>{text}</Markdown></div>;
}
