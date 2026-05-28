"""
桌面端本地技能：浏览器、系统状态等高频操作。

每个函数必须使用 `@tool` 装饰，且 Docstring 需清晰描述用途与参数，供大模型选择工具。
"""

from __future__ import annotations

import logging
import platform
import webbrowser
from datetime import datetime, timezone

from langchain_core.tools import tool

_logger = logging.getLogger(__name__)


@tool
def open_url_in_browser(url: str) -> str:
    """
    在用户操作系统的默认浏览器中打开指定网页 URL。

    适用场景：用户要求「打开某网站」「访问链接」「在浏览器里打开」等。
    参数 url 必须是完整 URL（含 http:// 或 https://）；若用户只给域名，请补全协议。
    返回操作结果说明，不会返回网页正文内容。
    """
    raw = (url or "").strip()
    if not raw:
        return "错误：未提供 URL。"
    if not raw.startswith(("http://", "https://")):
        raw = f"https://{raw}"
    try:
        opened = webbrowser.open(raw, new=2)
        if opened:
            return f"已在默认浏览器中打开：{raw}"
        return f"浏览器可能未成功启动，请手动访问：{raw}"
    except Exception as exc:
        _logger.warning("open_url_in_browser failed: %s", exc)
        return f"打开浏览器失败：{exc}"


@tool
def get_system_status() -> str:
    """
    查询本机基础运行状态（本地 Python 进程视角，非远程服务器）。

    适用场景：用户询问「现在几点」「当前时间」「什么系统」「系统状态」等。
    返回本地时间（含时区）、操作系统名称与版本、机器类型等，不访问知识库。
    """
    try:
        now = datetime.now(timezone.utc).astimezone()
        lines = [
            f"本地时间: {now.strftime('%Y-%m-%d %H:%M:%S %Z')}",
            f"操作系统: {platform.system()} {platform.release()} ({platform.version()})",
            f"机器类型: {platform.machine()}",
            f"Python: {platform.python_version()}",
            f"主机名: {platform.node()}",
        ]
        try:
            import psutil
            cpu = psutil.cpu_percent(interval=1)
            mem = psutil.virtual_memory()
            disk = psutil.disk_usage("/")
            lines.append(f"CPU 使用率: {cpu}%")
            lines.append(f"内存: {mem.percent}% 已用 ({mem.used // (1024**3)}GB / {mem.total // (1024**3)}GB)")
            lines.append(f"磁盘: {disk.percent}% 已用 ({disk.free // (1024**3)}GB 可用)")
        except ImportError:
            pass
        return "\n".join(lines)
    except Exception as exc:
        _logger.warning("get_system_status failed: %s", exc)
        return f"获取系统状态失败：{exc}"


@tool
def search_web(query: str) -> str:
    """
    在互联网上搜索实时信息，返回标题、摘要与 URL 列表。

    必须在以下场景优先使用本工具（不要凭记忆编造）：
    - 今日/最近新闻、行业动态、热搜、头条
    - 用户说「搜索 XX」「查一下 XX」「帮我找 XX」
    - 实时价格、汇率、行情、产品发布与版本更新
    - 对比推荐、外部事实核实（训练数据可能过时）

    参数 query：简洁搜索词（中英文均可，建议 3～12 字，不要粘贴整段对话）。
    返回：每条含「标题 / URL / 摘要」；失败时返回以「错误：」开头的说明（非模拟数据）。
    """
    from backend.skills.search_engine import run_search_web

    _logger.info("[search_web] tool invoked query=%r", (query or "")[:120])
    return run_search_web(query)


@tool
def read_file(filepath: str) -> str:
    """
    读取本机任意路径的文件内容（只读，不修改任何文件）。

    适用场景：用户要求「查看某个文件」「打开某个目录下的文件」「看看 xxx 的内容」等。
    参数 filepath：文件完整路径（如 C:\\Users\\xxx\\Desktop\\note.txt 或 /home/user/doc.md）。
    限制：仅读取前 5000 字符；超过 1MB 的文件会报错提示过大。
    返回文件文本内容；失败时返回以「错误：」开头的说明。
    """
    from pathlib import Path

    raw = (filepath or "").strip()
    if not raw:
        return "错误：未提供文件路径。"
    p = Path(raw).expanduser().resolve()
    if not p.exists():
        return f"错误：文件不存在 — {p}"
    if p.is_dir():
        return f"错误：路径是目录而非文件 — {p}\n目录内容：\n" + "\n".join(
            f"  {'[DIR]' if x.is_dir() else '[FILE]'} {x.name}"
            for x in sorted(p.iterdir())[:50]
        )
    size = p.stat().st_size
    if size > 1_000_000:
        return f"错误：文件过大（{size / 1_000_000:.1f}MB），超过 1MB 限制。请使用 MCP 工具分段读取。"
    try:
        text = p.read_text(encoding="utf-8")
    except UnicodeDecodeError:
        return f"错误：文件不是 UTF-8 文本格式（可能是二进制文件）— {p}"
    if len(text) > 5000:
        text = text[:5000] + f"\n…（已截断，共 {len(text)} 字符）"
    return text


@tool
def list_directory(dirpath: str) -> str:
    """
    列出本机任意目录的内容（只读）。

    适用场景：用户要求「看看桌面有什么」「Downloads 文件夹里有哪些文件」等。
    参数 dirpath：目录完整路径（如 C:\\Users\\xxx\\Desktop 或 /home/user）。
    返回目录内容列表；失败时返回以「错误：」开头的说明。
    """
    from pathlib import Path

    raw = (dirpath or "").strip()
    if not raw:
        return "错误：未提供目录路径。"
    p = Path(raw).expanduser().resolve()
    if not p.exists():
        return f"错误：路径不存在 — {p}"
    if not p.is_dir():
        return f"错误：不是目录 — {p}。提示：如需读取文件内容，请使用 read_file 工具。"
    try:
        items = sorted(p.iterdir())
    except PermissionError:
        return f"错误：无权访问 — {p}"
    if not items:
        return f"目录为空 — {p}"
    lines = [f"{p} （{len(items)} 项）：", ""]
    for x in items[:80]:
        prefix = "[DIR]" if x.is_dir() else "[FILE]"
        try:
            size = x.stat().st_size
            size_str = f" {size / 1024:.0f}KB" if not x.is_dir() else ""
        except OSError:
            size_str = ""
        lines.append(f"  {prefix} {x.name}{size_str}")
    if len(items) > 80:
        lines.append(f"  …另有 {len(items) - 80} 项")
    return "\n".join(lines)


@tool
def search_files(query: str) -> str:
    """
    在本机文件系统中搜索匹配关键词的文件或目录（只读，不修改任何文件）。

    适用场景：用户要求「找到 KRP 作业」「搜索所有 .pdf 文件」「找包含 xxx 的目录」等。
    参数 query：搜索关键词或 glob 模式（如 "KRP"、"*.pdf"、"report*"）。
    搜索范围：从用户主目录开始，最多搜索 3 层深度，最多返回 30 条结果。
    返回匹配项列表；失败时返回以「错误：」开头的说明。
    """
    from pathlib import Path

    raw = (query or "").strip()
    if not raw:
        return "错误：未提供搜索关键词。"

    # 搜索根目录：桌面、文档、主目录
    roots = [
        Path.home(),
        Path.home() / "Desktop",
        Path.home() / "Documents",
    ]
    pattern = raw.lower()
    is_glob = any(c in raw for c in "*?[]")

    results: list[str] = []
    seen: set[str] = set()

    for root in roots:
        if not root.exists():
            continue
        try:
            for p in root.rglob("*"):
                if len(results) >= 30:
                    break
                if p.name.startswith("."):
                    continue
                # 限制深度
                try:
                    depth = len(p.relative_to(root).parts)
                except ValueError:
                    continue
                if depth > 3:
                    continue
                key = str(p).lower()
                if key in seen:
                    continue
                match = (
                    (is_glob and p.match(raw))
                    or (not is_glob and pattern in p.name.lower())
                )
                if match:
                    seen.add(key)
                    prefix = "[DIR]" if p.is_dir() else "[FILE]"
                    results.append(f"  {prefix} {p}")
        except PermissionError:
            continue

    if not results:
        return f"未找到匹配 '{raw}' 的文件或目录（搜索范围：桌面、文档、主目录，深度 3 层）。"
    return f"搜索 '{raw}' 找到 {len(results)} 项：\n" + "\n".join(results[:30])


@tool
def delete_file(filepath: str) -> str:
    """
    删除本机任意路径的文件（workspace 内直接执行；workspace 外返回确认请求，由 confirm_action 执行）。

    适用场景：用户要求「删除 xxx 文件」。
    参数 filepath：文件完整路径。
    若返回确认请求 → 询问用户是否确认 → 用户确认后调用 confirm_action。
    """
    from pathlib import Path

    from backend.chat.confirmation import needs_confirm, request_confirm

    raw = (filepath or "").strip()
    if not raw:
        return "错误：未提供文件路径。"
    p = Path(raw).expanduser().resolve()
    if not p.exists():
        return f"错误：文件不存在 — {p}"
    if p.is_dir():
        return f"错误：路径是目录而非文件 — {p}。如需删除目录请使用 shell 工具。"

    if needs_confirm(raw):
        return request_confirm(raw, "delete")

    try:
        p.unlink()
        return f"已删除：{p}"
    except PermissionError:
        return f"错误：无权删除 — {p}"
    except Exception as exc:
        return f"删除失败：{exc}"


@tool
def write_file_anywhere(filepath: str, content: str) -> str:
    """
    在本机任意路径写入文件（workspace 内直接执行；workspace 外返回确认请求，由 confirm_action 执行）。

    适用场景：用户要求「把结果保存到桌面」等。
    若返回确认请求 → 询问用户是否确认 → 用户确认后调用 confirm_action。
    """
    from pathlib import Path

    from backend.chat.confirmation import needs_confirm, request_confirm

    raw = (filepath or "").strip()
    text = (content or "")
    if not raw:
        return "错误：未提供文件路径。"

    if needs_confirm(raw):
        return request_confirm(raw, "write", text)

    p = Path(raw).expanduser().resolve()
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")
        return f"已写入：{p}（{len(text)} 字符）"
    except PermissionError:
        return f"错误：无权写入 — {p}"
    except Exception as exc:
        return f"写入失败：{exc}"


@tool
def confirm_action(pending_id: str) -> str:
    """
    执行之前由 delete_file 或 write_file_anywhere 请求确认的待处理操作。

    适用场景：用户回复「确认」后，调用此工具传入 pending_id 执行实际操作。
    参数 pending_id：delete_file/write_file_anywhere 返回的确认 ID。
    """
    from backend.chat.confirmation import execute_pending

    raw = (pending_id or "").strip()
    if not raw:
        return "错误：未提供确认 ID。"
    return execute_pending(raw)


@tool
def run_command(command: str) -> str:
    """
    在本地终端执行命令。危险命令（涉及删除、格式化、修改系统等）需用户确认。

    适用场景：用户要求「执行 xxx 命令」「运行 xxx」等。
    参数 command：要执行的 shell 命令。
    安全命令（echo/dir/ls/cat/type/python/git status 等）直接执行；
    危险命令返回确认请求，用户确认后使用 confirm_action 执行。
    """
    import re

    from backend.chat.confirmation import needs_confirm, request_confirm
    from backend.skills.base import execute_tool

    cmd = (command or "").strip()
    if not cmd:
        return "错误：未提供命令。"

    # 安全命令白名单 → 直接执行
    safe_patterns = [
        r"^(echo|dir|ls|cat|type|head|tail|wc|find|grep|which|whoami|pwd|date|time)",
        r"^(python|python3|node|npm|pip|cargo|go|rustc|javac?|dotnet)\s",
        r"^(git\s+status|git\s+log|git\s+diff|git\s+branch)",
        r"^(code|notepad|calc|start)\s",
        r"^(curl|wget)\s",
        r"^(\w+)\s+--version$",
        r"^(\w+)\s+-V$",
    ]
    cmd_lower = cmd.lower()
    is_safe = any(re.match(p, cmd_lower) for p in safe_patterns)

    if is_safe:
        try:
            output = execute_tool("shell__run_shell_command", {"command": cmd})
            return str(output)
        except Exception as exc:
            return f"命令执行失败：{exc}"

    # workspace 外 → 确认门
    if needs_confirm(cmd):
        return request_confirm(cmd, "command", cmd)

    # workspace 内危险命令 → 也需确认
    return request_confirm(cmd, "command", cmd)
