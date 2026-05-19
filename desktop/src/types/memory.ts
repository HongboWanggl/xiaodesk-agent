/**
 * 记忆 API 类型（与 backend/api/memory.py 对齐）。
 */

export type HotMessage = {
  role: string;
  content: string;
  timestamp: string;
};

export type MemoryStatus = {
  session_id: string;
  hot_message_count: number;
  recent_hot_messages: HotMessage[];
  warm_facts: Record<string, string>;
  warm_fact_count: number;
  db_path: string;
};

export type WarmFactInput = {
  key: string;
  value: string;
};
