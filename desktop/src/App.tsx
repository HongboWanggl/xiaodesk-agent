/**
 * 模块职责：桌面壳根组件（挂载聊天页 + Tauri 事件）。
 *
 * TODO(Phase-2): 与 Rust 侧双向同步托盘、开机自启、主题与无障碍。
 */

import { useTauriWindowShortcut } from "./hooks/useTauriWindowShortcut";
import ChatPage from "./pages/ChatPage";

export default function App() {
  useTauriWindowShortcut();
  return <ChatPage />;
}
