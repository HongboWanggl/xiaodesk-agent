//! Tauri 桌面壳：系统托盘 + 全局快捷键 + **自动拉起 FastAPI 后端**。
//!
//! 【与 Python RAG 的关系】
//! - 本 crate **不**实现向量检索；仅负责窗口生命周期与系统级交互。
//! - 前端 React 通过 HTTP 调用 `backend.main:app`（FastAPI），RAG 逻辑在 `backend.rag`。
//!
//! 【后端自动启动】
//! - `setup` 时检测 `127.0.0.1:8000`；未监听则用项目根 `.venv` 启动 uvicorn；
//! - 应用退出时终止由本进程拉起的 Python 子进程（手动启动的后端不会被 kill）。
//!
//! TODO(Phase-2):
//! - 将快捷键字符串写入配置文件，并处理「注册失败 / 冲突」提示。
//! - 开机自启、单实例锁、崩溃上报。
//! - Linux：托盘行为差异较大，需额外测试（必要时强制挂 Menu）。

mod backend_process;

use backend_process::BackendProcessManager;
use tauri::image::Image;
use tauri::menu::{Menu, MenuItem};
use tauri::tray::{MouseButton, MouseButtonState, TrayIconBuilder, TrayIconEvent};
use tauri::{Emitter, Manager, RunEvent};

fn show_main(app: &tauri::AppHandle) {
    if let Some(w) = app.get_webview_window("main") {
        let _ = w.show();
        let _ = w.set_focus();
    }
}

fn hide_main(app: &tauri::AppHandle) {
    if let Some(w) = app.get_webview_window("main") {
        let _ = w.hide();
    }
}

#[cfg_attr(mobile, tauri::mobile_entry_point)]
pub fn run() {
    tauri::Builder::default()
        .plugin(
            tauri_plugin_global_shortcut::Builder::new()
                .with_shortcuts(["ctrl+shift+space"])
                .expect("invalid global shortcut string")
                .with_handler(|app, _shortcut, event| {
                    use tauri_plugin_global_shortcut::ShortcutState;
                    if event.state == ShortcutState::Pressed {
                        let _ = app.emit("toggle-window", ());
                        show_main(app);
                    }
                })
                .build(),
        )
        .manage(BackendProcessManager::new())
        .setup(|app| {
            // 在托盘/窗口初始化前拉起后端，避免前端首屏请求失败。
            BackendProcessManager::ensure_running(app.handle())?;

            let icon_bytes = include_bytes!("../icons/icon.png");
            let rgba = image::load_from_memory(icon_bytes)
                .expect("decode tray icon png")
                .into_rgba8();
            let (w, h) = rgba.dimensions();
            let icon = Image::new_owned(rgba.into_raw(), w, h);

            let show = MenuItem::with_id(app, "show", "显示窗口", true, None::<&str>)?;
            let hide = MenuItem::with_id(app, "hide", "隐藏到托盘", true, None::<&str>)?;
            let quit = MenuItem::with_id(app, "quit", "退出", true, None::<&str>)?;
            let menu = Menu::with_items(app, &[&show, &hide, &quit])?;

            let _tray = TrayIconBuilder::with_id("main_tray")
                .tooltip("RAG Desktop Assistant")
                .icon(icon)
                .menu(&menu)
                .on_menu_event(|app, event| match event.id.as_ref() {
                    "show" => show_main(app),
                    "hide" => hide_main(app),
                    "quit" => app.exit(0),
                    _ => {}
                })
                .on_tray_icon_event(|tray, event| {
                    if let TrayIconEvent::Click {
                        button: MouseButton::Left,
                        button_state: MouseButtonState::Up,
                        ..
                    } = event
                    {
                        show_main(tray.app_handle());
                    }
                })
                .build(app)?;

            Ok(())
        })
        .build(tauri::generate_context!())
        .expect("error while building tauri application")
        .run(|app_handle, event| {
            if matches!(event, RunEvent::Exit) {
                BackendProcessManager::shutdown(&app_handle);
            }
        });
}
