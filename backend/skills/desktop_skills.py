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
        return "\n".join(lines)
    except Exception as exc:
        _logger.warning("get_system_status failed: %s", exc)
        return f"获取系统状态失败：{exc}"
