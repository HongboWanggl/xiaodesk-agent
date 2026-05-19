/**
 * 记忆看板：热记忆流 + 温记忆卡片管理。
 */

import type { CSSProperties, MouseEvent, ReactNode } from "react";
import { UI_COPY } from "../constants/copy";
import { useMemoryPanel } from "../hooks/useMemoryPanel";

type Props = {
  open: boolean;
  onClose: () => void;
};

export function MemoryPanel({ open, onClose }: Props) {
  const {
    status,
    loading,
    error,
    newKey,
    setNewKey,
    newValue,
    setNewValue,
    saving,
    reload,
    handleAddFact,
    handleDeleteFact,
  } = useMemoryPanel(open);

  if (!open) return null;

  const warmEntries = status ? Object.entries(status.warm_facts) : [];

  return (
    <div role="presentation" onClick={onClose} style={overlayStyle}>
      <div style={panelStyle} onClick={(e: MouseEvent) => e.stopPropagation()}>
        <header style={headerStyle}>
          <div>
            <div style={{ fontWeight: 700, fontSize: 16 }}>{UI_COPY.memoryTitle}</div>
            {status ? (
              <div style={{ fontSize: 11, opacity: 0.55, marginTop: 4 }}>
                热 {status.hot_message_count} 条 · 温 {status.warm_fact_count} 条
              </div>
            ) : null}
          </div>
          <div style={{ display: "flex", gap: 8 }}>
            <SmallButton onClick={() => void reload()} disabled={loading}>
              {UI_COPY.memoryRefresh}
            </SmallButton>
            <SmallButton onClick={onClose}>{UI_COPY.memoryClose}</SmallButton>
          </div>
        </header>

        <div style={bodyStyle}>
          {loading && !status ? (
            <div style={{ opacity: 0.7, fontSize: 13 }}>{UI_COPY.memoryLoading}</div>
          ) : null}
          {error ? <div style={{ color: "#ff8a8a", fontSize: 13, marginBottom: 12 }}>{error}</div> : null}

          <section style={{ marginBottom: 20 }}>
            <h3 style={sectionTitleStyle}>{UI_COPY.memoryHotTitle}</h3>
            {!status?.recent_hot_messages.length ? (
              <p style={hintStyle}>{UI_COPY.memoryEmptyHot}</p>
            ) : (
              <div style={{ display: "flex", flexDirection: "column", gap: 8 }}>
                {status.recent_hot_messages.map((m, i) => (
                  <div key={`${m.timestamp}-${i}`} style={hotCardStyle}>
                    <div style={{ fontSize: 11, opacity: 0.65, textTransform: "uppercase" }}>
                      {m.role === "user" ? UI_COPY.you : UI_COPY.assistant}
                    </div>
                    <div style={{ fontSize: 13, lineHeight: 1.4, whiteSpace: "pre-wrap", marginTop: 4 }}>
                      {m.content.length > 200 ? `${m.content.slice(0, 200)}…` : m.content}
                    </div>
                    <div style={{ fontSize: 10, opacity: 0.45, marginTop: 6 }}>{m.timestamp}</div>
                  </div>
                ))}
              </div>
            )}
          </section>

          <section>
            <h3 style={sectionTitleStyle}>{UI_COPY.memoryWarmTitle}</h3>
            {warmEntries.length === 0 ? (
              <p style={hintStyle}>{UI_COPY.memoryEmptyWarm}</p>
            ) : (
              <div style={{ display: "flex", flexDirection: "column", gap: 8 }}>
                {warmEntries.map(([key, value]) => (
                  <div key={key} style={warmCardStyle}>
                    <div style={{ flex: 1, minWidth: 0 }}>
                      <div style={{ fontWeight: 600, fontSize: 13, color: "#9eb4ff" }}>{key}</div>
                      <div style={{ fontSize: 13, marginTop: 4, lineHeight: 1.45, whiteSpace: "pre-wrap" }}>
                        {value}
                      </div>
                    </div>
                    <SmallButton danger onClick={() => void handleDeleteFact(key)}>
                      {UI_COPY.memoryDelete}
                    </SmallButton>
                  </div>
                ))}
              </div>
            )}

            <div style={addFormStyle}>
              <div style={{ fontSize: 12, marginBottom: 8, fontWeight: 600 }}>{UI_COPY.memoryAddFact}</div>
              <input
                value={newKey}
                onChange={(e) => setNewKey(e.target.value)}
                placeholder={UI_COPY.memoryKeyPlaceholder}
                style={inputStyle}
              />
              <textarea
                value={newValue}
                onChange={(e) => setNewValue(e.target.value)}
                placeholder={UI_COPY.memoryValuePlaceholder}
                rows={2}
                style={{ ...inputStyle, marginTop: 8, resize: "vertical" }}
              />
              <button
                type="button"
                disabled={saving || !newKey.trim() || !newValue.trim()}
                onClick={() => void handleAddFact()}
                style={{
                  marginTop: 10,
                  padding: "8px 14px",
                  borderRadius: 8,
                  border: "none",
                  background: saving ? "#2a2c38" : "#2c5cff",
                  color: "#fff",
                  fontWeight: 600,
                  cursor: saving ? "not-allowed" : "pointer",
                }}
              >
                {UI_COPY.memoryAddFact}
              </button>
            </div>
          </section>
        </div>
      </div>
    </div>
  );
}

function motionTitle({ children }: { children: ReactNode }) {
  return <div style={{ fontWeight: 700, fontSize: 16 }}>{children}</div>;
}

function SmallButton({
  children,
  onClick,
  disabled,
  danger,
}: {
  children: ReactNode;
  onClick?: () => void;
  disabled?: boolean;
  danger?: boolean;
}) {
  return (
    <button
      type="button"
      onClick={onClick}
      disabled={disabled}
      style={{
        padding: "6px 10px",
        borderRadius: 6,
        border: `1px solid ${danger ? "#6a3030" : "#3a3f55"}`,
        background: danger ? "#3a2020" : "#252836",
        color: danger ? "#ffaaaa" : "#e8e8ef",
        fontSize: 12,
        cursor: disabled ? "not-allowed" : "pointer",
        whiteSpace: "nowrap",
      }}
    >
      {children}
    </button>
  );
}

const overlayStyle: CSSProperties = {
  position: "fixed",
  inset: 0,
  zIndex: 1000,
  background: "rgba(0,0,0,0.55)",
  display: "flex",
  alignItems: "center",
  justifyContent: "center",
  padding: 16,
};

const panelStyle: CSSProperties = {
  width: "min(560px, 92vw)",
  maxHeight: "85vh",
  display: "flex",
  flexDirection: "column",
  background: "#1a1c26",
  border: "1px solid #2a2c38",
  borderRadius: 12,
  boxShadow: "0 16px 48px rgba(0,0,0,0.45)",
};

const headerStyle: CSSProperties = {
  display: "flex",
  alignItems: "center",
  justifyContent: "space-between",
  padding: "14px 16px",
  borderBottom: "1px solid #2a2c38",
};

const bodyStyle: CSSProperties = {
  padding: 16,
  overflow: "auto",
  flex: 1,
};

const sectionTitleStyle: CSSProperties = {
  fontSize: 13,
  fontWeight: 600,
  margin: "0 0 10px",
  opacity: 0.85,
};

const hintStyle: CSSProperties = {
  fontSize: 13,
  opacity: 0.55,
  margin: 0,
};

const hotCardStyle: CSSProperties = {
  padding: 10,
  borderRadius: 8,
  background: "#12131a",
  border: "1px solid #2a2c38",
};

const warmCardStyle: CSSProperties = {
  display: "flex",
  gap: 10,
  alignItems: "flex-start",
  padding: 12,
  borderRadius: 8,
  background: "#252836",
  border: "1px solid #3a3f55",
};

const addFormStyle: CSSProperties = {
  marginTop: 16,
  padding: 12,
  borderRadius: 8,
  border: "1px dashed #3a3f55",
  background: "#12131a",
};

const inputStyle: CSSProperties = {
  width: "100%",
  boxSizing: "border-box",
  padding: 8,
  borderRadius: 6,
  border: "1px solid #2a2c38",
  background: "#0f1016",
  color: "#e8e8ef",
  fontFamily: "inherit",
  fontSize: 13,
};
