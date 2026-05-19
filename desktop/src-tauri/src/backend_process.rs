//! FastAPI 子进程管理：端口探测、拉起 uvicorn、应用退出时清理。
//!
//! 职责：
//! - 在 Tauri `setup` 阶段确保 `127.0.0.1:8000` 上有后端可用；
//! - 若端口未被监听，则使用项目根目录 `.venv` 中的 Python 后台启动 uvicorn；
//! - 若端口已被占用（用户已手动启动后端），则不重复 spawn，且退出时不 kill 外部进程。

use std::net::{SocketAddr, TcpStream};
use std::path::{Path, PathBuf};
use std::process::{Child, Command, Stdio};
use std::sync::Mutex;
use std::time::Duration;

use tauri::{AppHandle, Manager};

/// 与前端 `VITE_API_BASE` / `services/api.ts` 默认端口一致。
pub const BACKEND_HOST: &str = "127.0.0.1";
pub const BACKEND_PORT: u16 = 8000;

/// 由 Tauri 托管的后端子进程句柄（仅记录「本应用拉起」的进程）。
pub struct BackendProcessManager {
    child: Mutex<Option<Child>>,
}

impl BackendProcessManager {
    pub fn new() -> Self {
        Self {
            child: Mutex::new(None),
        }
    }

    /// 启动前调用：端口已监听则跳过，否则 spawn uvicorn。
    pub fn ensure_running(app: &AppHandle) -> Result<(), String> {
        if is_backend_port_open() {
            eprintln!(
                "[xiaodesk] FastAPI 已在 http://{}:{} 运行，跳过自动启动",
                BACKEND_HOST, BACKEND_PORT
            );
            return Ok(());
        }

        let child = spawn_backend_process()?;
        eprintln!(
            "[xiaodesk] FastAPI 子进程已启动 (pid={}, http://{}:{})",
            child.id(),
            BACKEND_HOST,
            BACKEND_PORT
        );

        let manager = app.state::<Self>();
        *manager
            .child
            .lock()
            .map_err(|_| "BackendProcessManager 锁中毒".to_string())? = Some(child);
        Ok(())
    }

    /// 应用退出时调用：仅终止由本模块拉起的子进程。
    pub fn shutdown(app: &AppHandle) {
        let Some(manager) = app.try_state::<Self>() else {
            return;
        };
        let Ok(mut guard) = manager.child.lock() else {
            return;
        };
        let Some(mut child) = guard.take() else {
            return;
        };

        eprintln!("[xiaodesk] 正在停止 FastAPI 子进程 (pid={})", child.id());
        let _ = child.kill();
        match child.wait() {
            Ok(status) => eprintln!("[xiaodesk] FastAPI 子进程已退出: {status}"),
            Err(e) => eprintln!("[xiaodesk] 等待子进程结束失败: {e}"),
        }
    }
}

/// 探测本机端口是否已有服务监听（用于判断是否已手动启动 uvicorn）。
fn is_backend_port_open() -> bool {
    let addr = SocketAddr::from(([127, 0, 0, 1], BACKEND_PORT));
    TcpStream::connect_timeout(&addr, Duration::from_millis(800)).is_ok()
}

/// 仓库根目录：`desktop/src-tauri` → `desktop` → `XiaoDesk`。
fn project_root() -> Result<PathBuf, String> {
    let manifest = PathBuf::from(env!("CARGO_MANIFEST_DIR"));
    manifest
        .parent()
        .and_then(|p| p.parent())
        .map(|p| p.to_path_buf())
        .ok_or_else(|| {
            format!(
                "无法定位项目根目录（由 CARGO_MANIFEST_DIR={} 向上两级）",
                manifest.display()
            )
        })
}

/// Windows: `.venv/Scripts/python.exe`；Unix: `.venv/bin/python`。
fn venv_python(root: &Path) -> Result<PathBuf, String> {
    #[cfg(windows)]
    let python = root.join(".venv").join("Scripts").join("python.exe");
    #[cfg(not(windows))]
    let python = root.join(".venv").join("bin").join("python");

    if !python.is_file() {
        return Err(format!(
            "未找到虚拟环境 Python: {}\n请在项目根目录执行: python -m venv .venv && pip install -r backend/requirements.txt",
            python.display()
        ));
    }
    Ok(python)
}

/// 后台启动 uvicorn；stdout/stderr 继承当前控制台，便于 `tauri dev` 调试。
fn spawn_backend_process() -> Result<Child, String> {
    let root = project_root()?;
    let python = venv_python(&root)?;

    let main_py = root.join("backend").join("main.py");
    if !main_py.is_file() {
        return Err(format!(
            "未找到 backend/main.py（项目根: {}）",
            root.display()
        ));
    }

    Command::new(&python)
        .args([
            "-m",
            "uvicorn",
            "backend.main:app",
            "--host",
            BACKEND_HOST,
            "--port",
            &BACKEND_PORT.to_string(),
        ])
        .current_dir(&root)
        .stdout(Stdio::inherit())
        .stderr(Stdio::inherit())
        .spawn()
        .map_err(|e| {
            format!(
                "启动 uvicorn 失败: {e}\npython={} cwd={}",
                python.display(),
                root.display()
            )
        })
}
