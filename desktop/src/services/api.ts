/**
 * 与 FastAPI 后端通信（JSON + multipart）
 */

import type { AgentResponse } from "../types/agent-response";
import type { MemoryStatus, WarmFactInput } from "../types/memory";

export type { MemoryStatus, WarmFactInput };

const API_BASE =
  (import.meta as ImportMeta & { env: { VITE_API_BASE?: string } }).env.VITE_API_BASE?.replace(
    /\/+$/,
    "",
  ) ?? "http://127.0.0.1:8000";

/** POST /chat 返回 AgentResponse v1 */
export type ChatApiResponse = AgentResponse;

export type UploadResponse = {
  status: "indexed";
};

export async function sendMessage(
  message: string,
  requestId: string,
  signal?: AbortSignal,
): Promise<ChatApiResponse> {
  const res = await fetch(`${API_BASE}/chat`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ message, request_id: requestId }),
    signal,
  });
  if (!res.ok) {
    const t = await res.text();
    throw new Error(`chat failed: ${res.status} ${t}`);
  }
  return (await res.json()) as ChatApiResponse;
}

export async function cancelRequest(requestId: string): Promise<void> {
  await fetch(`${API_BASE}/chat/cancel?request_id=${encodeURIComponent(requestId)}`, {
    method: "POST",
  });
}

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

export async function fetchMemoryStatus(): Promise<MemoryStatus> {
  const res = await fetch(`${API_BASE}/api/memory/status`);
  if (!res.ok) {
    const t = await res.text();
    throw new Error(`memory status failed: ${res.status} ${t}`);
  }
  return (await res.json()) as MemoryStatus;
}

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
