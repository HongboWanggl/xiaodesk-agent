/**
 * 模块职责：聊天页相关类型定义。
 */

export type ChatRole = "user" | "assistant";

export type ChatLine = {
  id: string;
  role: ChatRole;
  content: string;
};
