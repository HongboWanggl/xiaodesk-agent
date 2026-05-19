/**
 * 模块职责：监听 Tauri 后端发出的全局快捷键事件并唤起主窗口。
 */

import { listen } from "@tauri-apps/api/event";
import { getCurrentWindow } from "@tauri-apps/api/window";
import { useEffect } from "react";

export function useTauriWindowShortcut() {
  useEffect(() => {
    let unlisten: (() => void) | undefined;

    void listen("toggle-window", async () => {
      const w = getCurrentWindow();
      await w.show();
      await w.setFocus();
    }).then((fn) => {
      unlisten = fn;
    });

    return () => {
      unlisten?.();
    };
  }, []);
}
