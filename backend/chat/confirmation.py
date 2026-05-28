"""
用户确认门：高危操作需用户二次确认。

流程：
  1. delete_file / write_file_anywhere / run_command → 路径在 workspace 外
  2. 存储待确认操作 + 返回确认提示
  3. LLM 询问用户 → 用户确认
  4. LLM 调用 confirm_action 执行
  5. 执行后必须验证文件系统状态，不可信 unlink() 返回值
"""

from __future__ import annotations

import os
import uuid
from pathlib import Path

_PENDING: dict[str, dict] = {}


def has_pending() -> bool:
    return bool(_PENDING)


def get_pending_ids() -> list[str]:
    return list(_PENDING.keys())


def needs_confirm(filepath: str) -> bool:
    p = Path(filepath).expanduser().resolve()
    try:
        ws = Path("workspace").resolve()
        if p.is_relative_to(ws):
            return False
    except Exception:
        pass
    return True


def request_confirm(path_or_cmd: str, action: str, content: str = "") -> str:
    """存储待确认操作，返回带 ID 的提示。"""
    pid = uuid.uuid4().hex[:8]
    _PENDING[pid] = {"path_or_cmd": path_or_cmd, "action": action, "content": content}
    if action == "delete":
        return (
            f"[CONFIRM_REQUIRED id={pid}]\n"
            f"即将删除文件：{path_or_cmd}\n"
            "询问用户是否确认。确认后调用 confirm_action 工具传入此 id 执行。"
        )
    if action == "write":
        preview = content[:100].replace("\n", "\\n")
        return (
            f"[CONFIRM_REQUIRED id={pid}]\n"
            f"即将写入文件：{path_or_cmd}\n预览：{preview}...\n"
            "询问用户是否确认。确认后调用 confirm_action 工具传入此 id 执行。"
        )
    if action == "command":
        return (
            f"[CONFIRM_REQUIRED id={pid}]\n"
            f"即将执行命令：{content}\n"
            "询问用户是否确认。确认后调用 confirm_action 工具传入此 id 执行。"
        )
    return f"[CONFIRM_REQUIRED id={pid}] {action}"


def execute_pending(pending_id: str) -> str:
    """执行待确认操作。每步操作后必须验证文件系统状态。"""
    entry = _PENDING.pop(pending_id, None)
    if entry is None:
        return "[FAILURE] 未找到待确认操作（ID 已过期或不存在）。"

    action = entry["action"]
    path_or_cmd = entry["path_or_cmd"]

    if action == "delete":
        return _execute_delete(path_or_cmd)

    if action == "write":
        return _execute_write(path_or_cmd, entry["content"])

    if action == "command":
        return _execute_command(entry["content"])

    return f"[FAILURE] 未知操作类型：{action}"


# ---------------------------------------------------------------------------
# 具体执行（带文件系统验证）
# ---------------------------------------------------------------------------

def _execute_delete(filepath: str) -> str:
    p = Path(filepath).expanduser().resolve()

    # 前置检查
    if not p.exists():
        return f"[SUCCESS] 文件已不存在（可能已被删除）：{p}"

    if p.is_dir():
        return f"[FAILURE] 路径是目录而非文件：{p}。如需删除目录请使用 run_command。"

    # 记录删除前状态
    existed_before = p.exists()

    # 执行删除
    last_error = ""
    try:
        p.unlink()
    except PermissionError as exc:
        return f"[FAILURE] 权限不足，无法删除：{p} — {exc}"
    except FileNotFoundError:
        return f"[SUCCESS] 文件已不存在：{p}"
    except OSError as exc:
        last_error = str(exc)
        # Windows 上尝试用 shell 删
        try:
            import subprocess
            subprocess.run(
                ["cmd", "/c", "del", "/f", "/q", str(p)],
                capture_output=True, timeout=10, check=False,
            )
        except Exception:
            pass

    # 【关键】删除后验证：文件还在不在？
    still_exists = p.exists()

    if still_exists:
        detail = f"文件仍然存在于磁盘：{p}"
        if last_error:
            detail += f" — OS 错误：{last_error}"
        detail += " — 可能原因：文件被其他程序占用、杀毒软件锁定、或权限不足。"
        return f"[FAILURE] {detail}"

    return f"[SUCCESS] 已删除：{p}"


def _execute_write(filepath: str, content: str) -> str:
    p = Path(filepath).expanduser().resolve()

    # 执行写入
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
    except PermissionError as exc:
        return f"[FAILURE] 无法创建父目录：{p.parent} — {exc}"

    try:
        p.write_text(content, encoding="utf-8")
    except PermissionError as exc:
        return f"[FAILURE] 权限不足，无法写入：{p} — {exc}"
    except OSError as exc:
        return f"[FAILURE] 写入失败：{p} — {exc}"

    # 【关键】写入后验证
    if not p.exists():
        return f"[FAILURE] 写入命令已执行但文件未生成：{p}"

    actual_size = p.stat().st_size
    expected_size = len(content.encode("utf-8"))
    if actual_size != expected_size:
        return (
            f"[FAILURE] 写入大小不匹配："
            f"期望 {expected_size} 字节，实际 {actual_size} 字节 — {p}"
        )

    return f"[SUCCESS] 已写入：{p}（{actual_size} 字节）"


def _execute_command(cmd: str) -> str:
    import subprocess
    try:
        result = subprocess.run(
            cmd, shell=True, capture_output=True, text=True, timeout=60,
        )
        out = result.stdout.strip()
        err = result.stderr.strip()
        output = out or err
        if output:
            return f"[SUCCESS]\n{output}"
        if result.returncode != 0:
            return f"[FAILURE] 命令执行失败（exit code {result.returncode}，无输出）"
        return "[SUCCESS] 命令执行完毕（无输出）"
    except subprocess.TimeoutExpired:
        return "[FAILURE] 命令执行超时（60s）"
    except Exception as exc:
        return f"[FAILURE] 命令执行异常：{exc}"
