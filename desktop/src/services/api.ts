/**
 * 模块职责：与 FastAPI 后端通信的薄封装（JSON + multipart）。
 *
 * 上下游依赖：
 *   - 被 `hooks/useChatPage` 调用；
 *   - 环境变量 `VITE_API_BASE` 可覆盖默认 `http://127.0.0.1:8000`。
 */

import type { MemoryStatus, WarmFactInput } from "../types/memory";

export type { MemoryStatus, WarmFactInput };

const API_BASE =
  (import.meta as ImportMeta & { env: { VITE_API_BASE?: string } }).env.VITE_API_BASE?.replace(
    /\/+$/,
    "",
  ) ?? "http://127.0.0.1:8000";

export type ChatApiResponse = {
  answer: string;
  mode?: string;
  latency_ms?: number;
  retrieved_chunks?: string[];
};

export type UploadResponse = {
  status: "indexed";
};

/**
 * POST `/chat`，发送用户消息。
 *
 * @param message 用户输入纯文本
 * @returns `{ answer }`
 */
export async function sendMessage(message: string): Promise<ChatApiResponse> {
  const res = await fetch(`${API_BASE}/chat`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ message }),
  });
  if (!res.ok) {
    const t = await res.text();
    throw new Error(`chat failed: ${res.status} ${t}`);
  }
  return (await res.json()) as ChatApiResponse;
}

/**
 * POST `/upload`，multipart 字段名 `file`。
 */
export async function uploadFile(file: File): Promise<UploadResponse> {
  const fd = new FormData();
  fd.append("file", file);
  const res = await fetch(`${API_BASE}/upload`, {
    method: "POST",
    body: fd,
  });
  if (!res.ok) {
    const t = await res.text();
    throw new Error(`upload failed: ${res.status} ${t}`);
  }
  return (await res.json()) as UploadResponse;
}

/**
 * GET `/api/memory/status`
 */
export async function fetchMemoryStatus(): Promise<MemoryStatus> {
  const res = await fetch(`${API_BASE}/api/memory/status`);
  if (!res.ok) {
    const t = await res.text();
    throw new Error(`memory status failed: ${res.status} ${t}`);
  }
  return (await res.json()) as MemoryStatus;
}

/**
 * PUT `/api/memory/facts`
 */
export async function upsertWarmFact(body: WarmFactInput): Promise<void> {
  const res = await fetch(`${API_BASE}/api/memory/facts`, {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  if (!res.ok) {
    const t = await res.text();
    throw new Error(`upsert fact failed: ${res.status} ${t}`);
  }
}

/**
 * DELETE `/api/memory/facts/{key}`
 */
export async function deleteWarmFact(key: string): Promise<void> {
  const encoded = encodeURIComponent(key);
  const res = await fetch(`${API_BASE}/api/memory/facts/${encoded}`, {
    method: "DELETE",
  });
  if (!res.ok) {
    const t = await res.text();
    throw new Error(`delete fact failed: ${res.status} ${t}`);
  }
}
