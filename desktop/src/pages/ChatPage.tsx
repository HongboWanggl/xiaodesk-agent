/**
 * 模块职责：聊天主页面（布局 + 绑定 `useChatPage`）。
 */

import { useState } from "react";

import { ChatHeader } from "../components/ChatHeader";
import { MarkdownMessage } from "../components/MarkdownMessage";
import { MemoryPanel } from "../components/MemoryPanel";
import { UI_COPY } from "../constants/copy";
import { useChatPage } from "../hooks/useChatPage";

export default function ChatPage() {
  const [memoryOpen, setMemoryOpen] = useState(false);
  const {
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
  } = useChatPage();

  return (
    <div
      style={{
        height: "100vh",
        display: "flex",
        flexDirection: "column",
        boxSizing: "border-box",
        background: "#12131a",
        color: "#e8e8ef",
      }}
    >
      <ChatHeader onOpenMemory={() => setMemoryOpen(true)} />
      <MemoryPanel open={memoryOpen} onClose={() => setMemoryOpen(false)} />

      <input
        ref={fileInputRef}
        type="file"
        accept=".txt,.pdf,application/pdf,text/plain"
        style={{ display: "none" }}
        onChange={(e) => void handleFileChange(e)}
      />

      <main
        style={{
          flex: 1,
          minHeight: 0,
          overflow: "auto",
          padding: 16,
          background: "#0f1016",
        }}
      >
        {messages.length === 0 ? (
          <div style={{ opacity: 0.6, fontSize: 14 }}>{UI_COPY.emptyChatHint}</div>
        ) : (
          messages.map((m) => (
            <div key={m.id} style={{ marginBottom: 14 }}>
              <div style={{ fontSize: 12, opacity: 0.65, marginBottom: 4 }}>
                {m.role === "user" ? UI_COPY.you : UI_COPY.assistant}
              </div>
              <MarkdownMessage content={m.content} />
            </div>
          ))
        )}
        {loading ? (
          <div style={{ marginTop: 12, fontSize: 13, opacity: 0.75 }}>{UI_COPY.thinking}</div>
        ) : null}
        {uploading ? (
          <div style={{ marginTop: 12, fontSize: 13, opacity: 0.75 }}>{UI_COPY.uploading}</div>
        ) : null}
        {kbNotice ? (
          <div style={{ marginTop: 12, fontSize: 13, color: "#7dffb3" }}>{kbNotice}</div>
        ) : null}
        {error ? (
          <div style={{ marginTop: 12, color: "#ff8a8a", fontSize: 13, whiteSpace: "pre-wrap" }}>
            {error}
          </div>
        ) : null}
      </main>

      <footer
        style={{
          padding: 12,
          borderTop: "1px solid #2a2c38",
          flexShrink: 0,
          display: "flex",
          gap: 8,
          alignItems: "flex-end",
          flexWrap: "wrap",
        }}
      >
        <button
          type="button"
          disabled={loading || uploading}
          onClick={handlePickFile}
          style={{
            height: 44,
            padding: "0 14px",
            borderRadius: 10,
            border: "1px solid #3a3f55",
            background: loading || uploading ? "#2a2c38" : "#252836",
            color: "#e8e8ef",
            cursor: loading || uploading ? "not-allowed" : "pointer",
            fontWeight: 600,
            whiteSpace: "nowrap",
          }}
        >
          {UI_COPY.uploadButton}
        </button>
        <textarea
          value={input}
          disabled={loading || uploading}
          onChange={(e) => setInput(e.target.value)}
          placeholder={UI_COPY.inputPlaceholder}
          rows={3}
          style={{
            flex: 1,
            resize: "none",
            borderRadius: 10,
            border: "1px solid #2a2c38",
            padding: 10,
            background: "#0f1016",
            color: "#e8e8ef",
            fontFamily: "inherit",
          }}
          onKeyDown={(e) => {
            if (e.key === "Enter" && !e.shiftKey) {
              e.preventDefault();
              void handleSend();
            }
          }}
        />
        {loading ? (
          <button
            type="button"
            onClick={() => handleStop()}
            style={{
              width: 96,
              height: 44,
              borderRadius: 10,
              border: "1px solid #ff4444",
              background: "#442222",
              color: "#ff6666",
              cursor: "pointer",
              fontWeight: 600,
            }}
          >
            ⏹ 停止
          </button>
        ) : (
          <button
            type="button"
            disabled={uploading || !input.trim()}
            onClick={() => void handleSend()}
            style={{
              width: 96,
              height: 44,
              borderRadius: 10,
              border: "1px solid #3a3f55",
              background: uploading || !input.trim() ? "#2a2c38" : "#2c5cff",
              color: "#fff",
              cursor: uploading || !input.trim() ? "not-allowed" : "pointer",
              fontWeight: 600,
            }}
          >
            {uploading ? UI_COPY.sendBusy : UI_COPY.sendButton}
          </button>
        )}
      </footer>
    </div>
  );
}
