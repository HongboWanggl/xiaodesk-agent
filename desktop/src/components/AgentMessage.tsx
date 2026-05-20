/**
 * 结构化渲染 AgentResponse v1
 */

import type { CSSProperties } from "react";

import type { AgentResponse } from "../types/agent-response";

type Props = {
  response: AgentResponse;
};

const MODE_LABEL: Record<string, string> = {
  direct: "直答",
  rag: "知识库",
  hybrid: "混合",
  agent: "本地工具",
  mcp_tool: "MCP",
};

export function AgentMessage({ response }: Props) {
  const meta = response.metadata;
  const useStructured =
    response.format === "structured" &&
    Boolean(response.sections?.length || response.tool_calls?.length);

  return (
    <div>
      {meta ? (
        <div style={styles.meta}>
          <span style={styles.badge}>{MODE_LABEL[response.mode] ?? response.mode}</span>
          {meta.latency_ms > 0 ? (
            <span style={styles.metaText}>{Math.round(meta.latency_ms)} ms</span>
          ) : null}
          {meta.retrieved_chunks != null && meta.retrieved_chunks > 0 ? (
            <span style={styles.metaText}>检索 {meta.retrieved_chunks} 条</span>
          ) : null}
        </div>
      ) : null}

      {useStructured ? (
        <>
          {response.sections?.map((sec) => (
            <section key={sec.title} style={styles.section}>
              <div style={styles.sectionTitle}>{sec.title}</div>
              {sec.content ? <div style={styles.sectionBody}>{sec.content}</div> : null}
              {sec.items?.length ? (
                <ul style={styles.list}>
                  {sec.items.map((item, i) => (
                    <li key={i} style={styles.listItem}>
                      <pre style={styles.pre}>{item}</pre>
                    </li>
                  ))}
                </ul>
              ) : null}
            </section>
          ))}
          {response.tool_calls?.length ? (
            <section style={styles.section}>
              <div style={styles.sectionTitle}>工具调用明细</div>
              {response.tool_calls.map((tc, i) => (
                <details key={i} style={styles.toolDetail}>
                  <summary style={styles.toolSummary}>{tc.tool_name}</summary>
                  <pre style={styles.pre}>
                    {JSON.stringify({ input: tc.input, output: tc.output }, null, 2)}
                  </pre>
                </details>
              ))}
            </section>
          ) : null}
        </>
      ) : (
        <div style={styles.answer}>{response.answer}</div>
      )}
    </div>
  );
}

const styles: Record<string, CSSProperties> = {
  meta: {
    display: "flex",
    gap: 8,
    alignItems: "center",
    marginBottom: 8,
    flexWrap: "wrap",
  },
  badge: {
    fontSize: 11,
    fontWeight: 600,
    padding: "2px 8px",
    borderRadius: 6,
    background: "#2c5cff33",
    color: "#9eb4ff",
  },
  metaText: { fontSize: 11, opacity: 0.55 },
  section: { marginBottom: 12 },
  sectionTitle: {
    fontSize: 12,
    fontWeight: 600,
    color: "#9eb4ff",
    marginBottom: 6,
  },
  sectionBody: { whiteSpace: "pre-wrap", lineHeight: 1.45, fontSize: 14 },
  answer: { whiteSpace: "pre-wrap", lineHeight: 1.45, fontSize: 14 },
  list: { margin: "6px 0 0 0", paddingLeft: 18 },
  listItem: { marginBottom: 6 },
  pre: {
    margin: 0,
    fontSize: 12,
    whiteSpace: "pre-wrap",
    wordBreak: "break-word",
    opacity: 0.9,
    fontFamily: "ui-monospace, monospace",
  },
  toolDetail: {
    marginBottom: 8,
    border: "1px solid #2a2c38",
    borderRadius: 8,
    padding: "6px 10px",
    background: "#16171f",
  },
  toolSummary: { cursor: "pointer", fontSize: 13, fontWeight: 500 },
};
