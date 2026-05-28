"""
定位并加载项目根目录 `.env`。

LLM 等敏感配置由 `RAGConfig` **只读 .env 文件**，不读取 Windows/系统环境变量。
"""

from __future__ import annotations

import logging
from pathlib import Path

_logger = logging.getLogger(__name__)

_ENV_LOADED = False


def project_root() -> Path:
    """定位 XiaoDesk 仓库根（含 backend/main.py）。"""
    # PyInstaller 打包后：从 exe 所在目录或 _MEIPASS 查找
    import sys
    if getattr(sys, 'frozen', False):
        exe_dir = Path(sys.executable).parent
        if (exe_dir / ".env").is_file():
            return exe_dir
        meipass = Path(getattr(sys, '_MEIPASS', exe_dir))
        if (meipass / ".env").is_file():
            return meipass
        return exe_dir
    try:
        from backend.self_awareness.scanner import find_repo_root
        return find_repo_root()
    except Exception:
        return Path(__file__).resolve().parents[2]


def env_file_path() -> Path:
    return project_root() / ".env"


def get_dotenv_value(key: str, default: str = "") -> str:
    """从项目根 `.env` 读取单项（不依赖 Windows 系统环境变量）。"""
    path = env_file_path()
    if path.is_file():
        try:
            from dotenv import dotenv_values

            raw = dotenv_values(path).get(key)
            if raw is not None and str(raw).strip():
                return str(raw).strip().strip('"').strip("'")
        except Exception as exc:
            _logger.debug("dotenv_values failed for %s: %s", key, exc)
    return default


def ensure_project_env() -> Path | None:
    """
    确认根目录 `.env` 存在并记录路径。

    不把系统环境变量写入配置；`RAGConfig` 仅从该文件加载（见 settings_customise_sources）。
    """
    global _ENV_LOADED
    path = env_file_path()
    if _ENV_LOADED:
        return path if path.is_file() else None

    _ENV_LOADED = True
    if path.is_file():
        _logger.info("LLM/RAG 配置来源: %s（仅 .env 文件，忽略系统 OPENAI_API_KEY）", path)
        return path
    _logger.warning("未找到 .env: %s", path)
    return None
