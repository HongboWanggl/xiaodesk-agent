/**
 * 聊天页相关类型定义
 */

import type { AgentResponse } from "./agent-response";

export type ChatRole = "user" | "assistant";

export type ChatLine = {
  id: string;
  role: ChatRole;
  /** 用户消息文本；助手消息为 answer 副本，便于搜索/回退 */
  content: string;
  /** 助手消息的完整协议体（v1） */
  response?: AgentResponse;
};
