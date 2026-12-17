"use client";

import { Children, useRef, useState } from "react";
import Markdown from "react-markdown";
import remarkGfm from "remark-gfm";
import { keepMeasurements } from "../../lib/engineering-measures.mjs";
import Icon from "../ui-icon";
import IconButton from "../ui/icon-button";
import CopyButton from "./copy-button";

function CodeBlock({ children }) {
  const language = /^language-(.+)$/.exec(children?.props?.className || "")?.[1];
  const code = children?.props?.children;
  return <div className="markdown-code-block">
    <div className="markdown-code-bar">
      <span>{language || "代码"}</span>
      {typeof code === "string" && <CopyButton label="复制代码" getText={() => code.replace(/\n$/, "")} />}
    </div>
    <pre tabIndex={0} aria-label={language ? language + " 代码" : "代码"}>{children}</pre>
  </div>;
}

// Use rendered cell text so emphasis, links and inline code paste cleanly into a spreadsheet.
function MessageTable({ node, ...props }) {
  const table = useRef(null);
  const dialog = useRef(null);
  const [expanded, setExpanded] = useState(false);
  const rows = node.children.find(child => child.tagName === "tbody")?.children.filter(row => row.tagName === "tr").length ?? 0;
  const getText = () => Array.from(table.current.rows, row =>
    Array.from(row.cells, cell => cell.innerText.replace(/[\r\n\t]+/g, " ").trim()).join("\t")).join("\n");
  return <div className="message-table">
    <div className="markdown-code-bar">
      <span className="icon-label"><Icon name="table" />表格 · {rows} 行</span>
      <CopyButton label="复制表格" getText={getText} />
      <IconButton size="sm" icon="expand" label="放大表格" aria-haspopup="dialog"
        onClick={() => { setExpanded(true); dialog.current.showModal(); }} />
    </div>
    <div className="markdown-table-scroll" role="region" aria-label="消息表格" tabIndex={0}>
      <table ref={table} {...props} />
    </div>
    <dialog ref={dialog} className="task-review-dialog message-table-dialog" aria-label="完整表格" onClose={() => setExpanded(false)}>
      <div className="task-review-frame">
        <header className="task-review-header">
          <h2>表格 · {rows} 行</h2>
          <CopyButton label="复制表格" getText={getText} />
          <IconButton icon="close" label="关闭表格" onClick={() => dialog.current.close()} />
        </header>
        {expanded && <div className="markdown-table-scroll" role="region" aria-label="表格内容" tabIndex={0}>
          <table {...props} />
        </div>}
      </div>
    </dialog>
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

const verdict = /^(.+) · (通过|未通过|未确认|未完成)$/;

function Emphasis({ children }) {
  const match = typeof children === "string" && children.match(verdict);
  if (!match) return <strong>{children}</strong>;
  const tone = match[2] === "通过" ? "pass" : match[2] === "未通过" ? "fail" : "unknown";
  return <strong className="check-heading">{match[1]} <span className={"check-flag " + tone}>{match[2]}</span></strong>;
}

// 验收条目：标题与「实测 X，预期 Y」始终可见，明细收在折叠区，点标题才展开。
// 紧列表里 li 下没有 p 包裹，所以按渲染后的子元素判定，而不是查 hast 结构。
function CheckItem({ node, children, ...props }) {
  const items = Children.toArray(children).filter(child => !(typeof child === "string" && !child.trim()));
  const heading = items.some(child => child?.type === Emphasis
    && typeof child.props?.children === "string" && verdict.test(child.props.children));
  const split = items.findIndex(child => child?.type === "ul" || child?.type === "ol");
  if (!heading || split <= 0) return <li {...props}>{children}</li>;
  return <li className="check-item" {...props}>
    <details>
      <summary>{items.slice(0, split)}</summary>
      <div className="check-item-detail">{items.slice(split)}</div>
    </details>
  </li>;
}

// 交付摘要由后端用 ```delivery 围栏标出，渲染成卡片而不是散文。
function DeliveryNote({ text }) {
  const lines = String(text ?? "").split("\n").map(line => line.trim()).filter(Boolean);
  if (!lines.length) return null;
  const [head, ...rest] = lines;
  return <section className="delivery-note" aria-label="交付摘要">
    <strong>{head}</strong>
    {rest.map((line, index) => <p key={index}>{line}</p>)}
  </section>;
}

function Pre({ children }) {
  const language = /^language-(.+)$/.exec(children?.props?.className || "")?.[1];
  if (language === "delivery") return <DeliveryNote text={children?.props?.children} />;
  return <CodeBlock>{children}</CodeBlock>;
}

const components = {
  strong: Emphasis,
  li: CheckItem,
  pre: Pre,
  table: MessageTable,
  a: ({ node, ...props }) => <a {...props} target="_blank" rel="noopener noreferrer" />,
  img: ({ alt }) => alt ? <span>{alt}</span> : null,
};

export const markdownParts = { Text: MarkdownText };

function MarkdownText({ text }) {
  return <div lang="zh-CN" className="message-markdown"><Markdown rehypePlugins={[keepMeasurements]} remarkPlugins={[remarkGfm, removeEmptyLists, joinPunctuation]} components={components} skipHtml>{text}</Markdown></div>;
}
