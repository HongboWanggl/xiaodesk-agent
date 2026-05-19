#!/usr/bin/env node
/**
 * XiaoDesk 开发环境一键启动：Backend → 等待 /api/health → Tauri。
 *
 * 用法（在 desktop 目录）:
 *   npm run dev:full
 *
 * 流程:
 *   1. 若 8000 未就绪，用项目根 .venv 启动 uvicorn
 *   2. 轮询 GET http://127.0.0.1:8000/api/health（500ms 间隔，最长 20s）
 *   3. 成功后执行 npm run tauri dev
 *
 * 退出时：仅终止「本脚本拉起」的后端进程；已手动运行的 uvicorn 不会被 kill。
 */

const { spawn } = require("child_process");
const http = require("http");
const path = require("path");

const REPO_ROOT = path.resolve(__dirname, "..");
const DESKTOP_DIR = path.join(REPO_ROOT, "desktop");
const HEALTH_URL = "http://127.0.0.1:8000/api/health";
const POLL_INTERVAL_MS = 500;
const HEALTH_TIMEOUT_MS = 20_000;

/** @type {import('child_process').ChildProcess | null} */
let backendProc = null;
/** @type {boolean} */
let weStartedBackend = false;

function log(tag, message) {
  console.log(`[${tag}] ${message}`);
}

function pythonExecutable() {
  const isWin = process.platform === "win32";
  return path.join(
    REPO_ROOT,
    ".venv",
    isWin ? "Scripts" : "bin",
    isWin ? "python.exe" : "python",
  );
}

/**
 * @returns {Promise<boolean>}
 */
function checkHealth() {
  return new Promise((resolve) => {
    const req = http.get(HEALTH_URL, (res) => {
      res.resume();
      resolve(res.statusCode === 200);
    });
    req.on("error", () => resolve(false));
    req.setTimeout(2000, () => {
      req.destroy();
      resolve(false);
    });
  });
}

/**
 * @returns {Promise<boolean>}
 */
async function waitForHealthReady() {
  const deadline = Date.now() + HEALTH_TIMEOUT_MS;
  while (Date.now() < deadline) {
    if (await checkHealth()) {
      return true;
    }
    await new Promise((r) => setTimeout(r, POLL_INTERVAL_MS));
  }
  return false;
}

function startBackend() {
  const python = pythonExecutable();
  return spawn(
    python,
    ["-m", "uvicorn", "backend.main:app", "--host", "127.0.0.1", "--port", "8000"],
    {
      cwd: REPO_ROOT,
      stdio: "inherit",
      env: { ...process.env },
    },
  );
}

function stopBackendIfOwned() {
  if (!weStartedBackend || !backendProc || backendProc.killed) {
    return;
  }
  log("backend", "stopping...");
  const pid = backendProc.pid;
  if (process.platform === "win32" && pid) {
    spawn("taskkill", ["/pid", String(pid), "/T", "/F"], { stdio: "ignore" });
  } else {
    backendProc.kill("SIGTERM");
  }
}

function runTauriDev() {
  log("frontend", "launching tauri...");
  const npmCmd = process.platform === "win32" ? "npm.cmd" : "npm";
  const child = spawn(npmCmd, ["run", "tauri", "dev"], {
    cwd: DESKTOP_DIR,
    stdio: "inherit",
    env: { ...process.env },
  });

  child.on("error", (err) => {
    console.error(`[frontend] failed to start: ${err.message}`);
    stopBackendIfOwned();
    process.exit(1);
  });

  child.on("exit", (code, signal) => {
    stopBackendIfOwned();
    if (signal) {
      process.exit(1);
    }
    process.exit(code ?? 0);
  });
}

async function main() {
  process.on("SIGINT", () => {
    stopBackendIfOwned();
    process.exit(130);
  });
  process.on("SIGTERM", () => {
    stopBackendIfOwned();
    process.exit(143);
  });

  const alreadyUp = await checkHealth();
  if (alreadyUp) {
    log("backend", "already running (health ok), skip spawn");
  } else {
    log("backend", "starting...");
    backendProc = startBackend();
    weStartedBackend = true;

    backendProc.on("error", (err) => {
      log("backend", `spawn error: ${err.message}`);
      console.error(
        `请确认已创建虚拟环境: ${path.join(REPO_ROOT, ".venv")}\n` +
          "  python -m venv .venv && pip install -r backend/requirements.txt",
      );
      process.exit(1);
    });

    backendProc.on("exit", (code) => {
      if (weStartedBackend && code !== 0 && code !== null) {
        log("backend", `exited unexpectedly (code=${code})`);
      }
    });
  }

  const ready = await waitForHealthReady();
  if (!ready) {
    log("backend", `timeout after ${HEALTH_TIMEOUT_MS / 1000}s (GET ${HEALTH_URL})`);
    stopBackendIfOwned();
    process.exit(1);
  }

  log("backend", "ready");
  runTauriDev();
}

main().catch((err) => {
  console.error(err);
  stopBackendIfOwned();
  process.exit(1);
});
