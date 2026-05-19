/**
 * 模块职责：集中 UI 文案，避免魔法字符串散落在组件内。
 */

export const UI_COPY = {
  emptyChatHint: "发送一条消息开始对话。",
  thinking: "正在思考…",
  uploading: "正在上传并索引…",
  kbUpdated: "Knowledge base updated",
  uploadButton: "Upload File",
  sendButton: "发送",
  sendBusy: "…",
  you: "你",
  assistant: "助手",
  headerTitle: "XiaoDesk",
  headerSubtitle: "RAG 聊天",
  memoryButton: "记忆看板",
  memoryTitle: "记忆看板",
  memoryHotTitle: "热记忆（最近对话）",
  memoryWarmTitle: "温记忆（长期事实）",
  memoryAddFact: "添加事实",
  memoryKeyPlaceholder: "键名，如：技术栈",
  memoryValuePlaceholder: "值，如：React + FastAPI",
  memoryDelete: "删除",
  memoryRefresh: "刷新",
  memoryClose: "关闭",
  memoryEmptyHot: "暂无对话历史（发送消息后会出现在此）",
  memoryEmptyWarm: "暂无温记忆，对话后 Agent 会自动提取，也可手动添加",
  memoryLoading: "加载中…",
  inputPlaceholder: "输入问题后点击发送…",
} as const;
