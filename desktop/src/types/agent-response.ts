/**
 * LLM Response Protocol v1 — 与 backend/chat/response_contract.py 对齐
 */

export type AgentMode = "direct" | "rag" | "hybrid" | "agent" | "mcp_tool";

export type ResponseFormat = "markdown" | "text" | "structured";

export type ResponseSection = {
  title: string;
  content: string;
  items?: string[];
};

export type ToolCallRecord = {
  tool_name: string;
  input: unknown;
  output: unknown;
};

export type ResponseMetadata = {
  latency_ms: number;
  route: string;
  retrieved_chunks?: number;
  rag_hit?: boolean | null;
};

export type AgentResponse = {
  mode: AgentMode;
  answer: string;
  format: ResponseFormat;
  sections?: ResponseSection[];
  tool_calls?: ToolCallRecord[];
  metadata?: ResponseMetadata;
};
