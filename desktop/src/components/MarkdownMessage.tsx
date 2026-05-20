/**
 * 统一 Markdown 消息渲染（react-markdown + remark-gfm）
 */

import type { CSSProperties } from "react";
import type { Components } from "react-markdown";
import ReactMarkdown from "react-markdown";
import remarkGfm from "remark-gfm";

type Props = {
  content: string;
};

const mdComponents: Components = {
  h1: ({ children }) => <h1 style={styles.h1}>{children}</h1>,
  h2: ({ children }) => <h2 style={styles.h2}>{children}</h2>,
  h3: ({ children }) => <h3 style={styles.h3}>{children}</h3>,
  p: ({ children }) => <p style={styles.p}>{children}</p>,
  ul: ({ children }) => <ul style={styles.ul}>{children}</ul>,
  ol: ({ children }) => <ol style={styles.ol}>{children}</ol>,
  li: ({ children }) => <li style={styles.li}>{children}</li>,
  strong: ({ children }) => <strong style={styles.strong}>{children}</strong>,
  em: ({ children }) => <em style={styles.em}>{children}</em>,
  a: ({ href, children }) => (
    <a href={href} style={styles.a} target="_blank" rel="noreferrer">
      {children}
    </a>
  ),
  code: ({ className, children, ...props }) => {
    const isBlock = Boolean(className);
    if (isBlock) {
      return (
        <code style={styles.codeBlock} {...props}>
          {children}
        </code>
      );
    }
    return (
      <code style={styles.codeInline} {...props}>
        {children}
      </code>
    );
  },
  pre: ({ children }) => <pre style={styles.pre}>{children}</pre>,
  blockquote: ({ children }) => <blockquote style={styles.blockquote}>{children}</blockquote>,
  hr: () => <hr style={styles.hr} />,
  table: ({ children }) => (
    <div style={styles.tableWrap}>
      <table style={styles.table}>{children}</table>
    </div>
  ),
  th: ({ children }) => <th style={styles.th}>{children}</th>,
  td: ({ children }) => <td style={styles.td}>{children}</td>,
};

export function MarkdownMessage({ content }: Props) {
  const text = (content || "").trim() || " ";
  return (
    <div style={styles.root}>
      <ReactMarkdown remarkPlugins={[remarkGfm]} components={mdComponents}>
        {text}
      </ReactMarkdown>
    </div>
  );
}

const styles: Record<string, CSSProperties> = {
  root: {
    lineHeight: 1.45,
    fontSize: 14,
    color: "#e8e8ef",
    wordBreak: "break-word",
  },
  h1: { fontSize: 20, fontWeight: 700, margin: "0 0 10px", lineHeight: 1.35 },
  h2: { fontSize: 17, fontWeight: 650, margin: "12px 0 8px", lineHeight: 1.35 },
  h3: {
    fontSize: 14,
    fontWeight: 600,
    margin: "10px 0 6px",
    lineHeight: 1.35,
    color: "#9eb4ff",
  },
  p: { margin: "0 0 8px" },
  ul: { margin: "6px 0 8px", paddingLeft: 18 },
  ol: { margin: "6px 0 8px", paddingLeft: 18 },
  li: { marginBottom: 4 },
  strong: { fontWeight: 600 },
  em: { fontStyle: "italic", opacity: 0.95 },
  a: { color: "#7d9bff", textDecoration: "underline" },
  codeInline: {
    fontFamily: "ui-monospace, SFMono-Regular, Menlo, monospace",
    fontSize: 12,
    background: "#16171f",
    padding: "2px 6px",
    borderRadius: 4,
    border: "1px solid #2a2c38",
  },
  codeBlock: {
    fontFamily: "ui-monospace, SFMono-Regular, Menlo, monospace",
    fontSize: 12,
    display: "block",
  },
  pre: {
    margin: "8px 0",
    padding: "10px 12px",
    background: "#16171f",
    border: "1px solid #2a2c38",
    borderRadius: 8,
    overflow: "auto",
    whiteSpace: "pre-wrap",
    wordBreak: "break-word",
  },
  blockquote: {
    margin: "8px 0",
    paddingLeft: 12,
    borderLeft: "3px solid #3a3f55",
    opacity: 0.9,
  },
  hr: { border: "none", borderTop: "1px solid #2a2c38", margin: "12px 0" },
  tableWrap: { overflowX: "auto", margin: "8px 0" },
  table: { borderCollapse: "collapse", fontSize: 13, width: "100%" },
  th: {
    border: "1px solid #2a2c38",
    padding: "6px 10px",
    background: "#252836",
    textAlign: "left",
  },
  td: { border: "1px solid #2a2c38", padding: "6px 10px" },
};
