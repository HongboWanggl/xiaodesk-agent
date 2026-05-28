/**
 * 模块职责：封装 ChatPage 的状态与副作用（发送消息、上传文件）。
 *
 * 上下游依赖：
 *   - 服务层：`../services/api`；
 *   - 类型：`../types/chat`。
 */

import { useCallback, useRef, useState, type ChangeEvent } from "react";

import { UI_COPY } from "../constants/copy";
import { cancelRequest, sendMessage, uploadFile } from "../services/api";
import type { ChatLine } from "../types/chat";

export function useChatPage() {
  const [input, setInput] = useState("");
  const [messages, setMessages] = useState<ChatLine[]>([]);
  const [loading, setLoading] = useState(false);
  const [uploading, setUploading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [kbNotice, setKbNotice] = useState<string | null>(null);
  const fileInputRef = useRef<HTMLInputElement>(null);
  const abortRef = useRef<AbortController | null>(null);
  const requestIdRef = useRef<string>("");

  const handleSend = useCallback(async () => {
    const text = input.trim();
    if (!text || loading) return;

    setError(null);
    setLoading(true);
    setInput("");

    const requestId = crypto.randomUUID().slice(0, 12);
    requestIdRef.current = requestId;
    const controller = new AbortController();
    abortRef.current = controller;

    const userLine: ChatLine = { id: crypto.randomUUID(), role: "user", content: text };
    setMessages((prev) => [...prev, userLine]);

    try {
      const response = await sendMessage(text, requestId, controller.signal);
      setMessages((prev) => [
        ...prev,
        {
          id: crypto.randomUUID(),
          role: "assistant",
          content: response.answer,
          response,
        },
      ]);
    } catch (e) {
      if ((e as Error).name === "AbortError") {
        setMessages((prev) => [
          ...prev,
          {
            id: crypto.randomUUID(),
            role: "assistant",
            content: "（已取消）",
          },
        ]);
      } else {
        setError(e instanceof Error ? e.message : String(e));
      }
    } finally {
      setLoading(false);
      abortRef.current = null;
      requestIdRef.current = "";
    }
  }, [input, loading]);

  const handleStop = useCallback(() => {
    abortRef.current?.abort();
    if (requestIdRef.current) {
      cancelRequest(requestIdRef.current).catch(() => {});
    }
  }, []);

  const handlePickFile = useCallback(() => {
    setKbNotice(null);
    fileInputRef.current?.click();
  }, []);

  const handleFileChange = useCallback(async (e: ChangeEvent<HTMLInputElement>) => {
    const f = e.target.files?.[0];
    e.target.value = "";
    if (!f) return;
    setError(null);
    setKbNotice(null);
    setUploading(true);
    try {
      await uploadFile(f);
      setKbNotice(UI_COPY.kbUpdated);
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setUploading(false);
    }
  }, []);

  return {
    input,
    setInput,
    messages,
    loading,
    uploading,
    error,
    kbNotice,
    fileInputRef,
    handleSend,
    handleStop,
    handlePickFile,
    handleFileChange,
  };
}
