"""
扫描 backend / desktop 源码与 `.env`，收集自我认知所需的静态线索。

不负责运行时取值（由 `extractor` 与 `RAGConfig` 合并）。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path


@dataclass
class ScanResult:
    """扫描原始结果。"""

    repo_root: str
    backend_rag_files: list[str] = field(default_factory=list)
    backend_chat_files: list[str] = field(default_factory=list)
    backend_memory_files: list[str] = field(default_factory=list)
    backend_skills_files: list[str] = field(default_factory=list)
    desktop_ts_files: list[str] = field(default_factory=list)
    skills_metadata: list[dict[str, str]] = field(default_factory=list)
    env_keys: list[str] = field(default_factory=list)
    env_path: str | None = None
    core_config_path: str | None = None
    hotkey_from_desktop: str | None = None
    backend_port_hint: int | None = None
    implementation_hints: dict[str, list[str]] = field(default_factory=dict)


_RE_HOTKEY_RUST = re.compile(r'with_shortcuts\(\["([^"]+)"\]\)')
_RE_BACKEND_PORT_RUST = re.compile(r"BACKEND_PORT:\s*u16\s*=\s*(\d+)")
_RE_BACKEND_PORT_TS = re.compile(r"127\.0\.0\.1:(\d+)")
_RE_CLASS = re.compile(r"^class\s+(\w+)", re.MULTILINE)
_RE_QUERY_ROUTE = re.compile(r'(\w+)\s*=\s*"(\w+)"', re.MULTILINE)


def find_repo_root() -> Path:
    """自 `backend/self_awareness` 向上定位仓库根目录。"""
    here = Path(__file__).resolve()
    for parent in [here.parent, *here.parents]:
        if (parent / "backend" / "main.py").is_file():
            return parent
    return here.parents[2]


def _list_py_files(directory: Path) -> list[str]:
    if not directory.is_dir():
        return []
    return sorted(
        str(p.relative_to(directory)).replace("\\", "/")
        for p in directory.rglob("*.py")
        if p.is_file() and "__pycache__" not in p.parts
    )


def _list_ts_files(directory: Path) -> list[str]:
    if not directory.is_dir():
        return []
    return sorted(
        str(p.relative_to(directory)).replace("\\", "/")
        for p in directory.rglob("*.ts")
        if p.is_file()
        and "node_modules" not in p.parts
        and p.suffix == ".ts"
    )


def _parse_env_keys(env_path: Path) -> list[str]:
    if not env_path.is_file():
        return []
    keys: list[str] = []
    for line in env_path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        keys.append(line.split("=", 1)[0].strip())
    return sorted(set(keys))


def _scan_file_hints(path: Path, patterns: dict[str, re.Pattern[str]]) -> dict[str, list[str]]:
    if not path.is_file():
        return {}
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return {}
    out: dict[str, list[str]] = {}
    for name, pattern in patterns.items():
        hits = pattern.findall(text)
        if hits:
            out[name] = list(dict.fromkeys(hits))[:20]
    return out


def scan() -> ScanResult:
    """执行全量扫描。"""
    root = find_repo_root()
    backend = root / "backend"
    desktop_src = root / "desktop" / "src"
    env_path = root / ".env"
    tauri_lib = root / "desktop" / "src-tauri" / "src" / "lib.rs"

    result = ScanResult(
        repo_root=str(root),
        backend_rag_files=_list_py_files(backend / "rag"),
        backend_chat_files=_list_py_files(backend / "chat"),
        backend_memory_files=_list_py_files(backend / "memory"),
        backend_skills_files=_list_py_files(backend / "skills"),
        desktop_ts_files=_list_ts_files(desktop_src),
        env_path=str(env_path) if env_path.is_file() else None,
        core_config_path=str(backend / "core" / "config.py")
        if (backend / "core" / "config.py").is_file()
        else None,
    )

    if env_path.is_file():
        result.env_keys = _parse_env_keys(env_path)

    if tauri_lib.is_file():
        text = tauri_lib.read_text(encoding="utf-8", errors="replace")
        m = _RE_HOTKEY_RUST.search(text)
        if m:
            result.hotkey_from_desktop = m.group(1)
        pm = _RE_BACKEND_PORT_RUST.search(text)
        if pm:
            result.backend_port_hint = int(pm.group(1))

    api_ts = desktop_src / "services" / "api.ts"
    if api_ts.is_file():
        text = api_ts.read_text(encoding="utf-8", errors="replace")
        pm = _RE_BACKEND_PORT_TS.search(text)
        if pm and result.backend_port_hint is None:
            result.backend_port_hint = int(pm.group(1))

    hints: dict[str, list[str]] = {}
    for rel in ("rag/pipeline.py", "rag/text_splitter.py", "chat/query_router.py", "memory/conversation.py"):
        p = backend / Path(rel)
        file_hints = _scan_file_hints(
            p,
            {
                "classes": _RE_CLASS,
            },
        )
        for k, v in file_hints.items():
            hints.setdefault(k, []).extend(v)

    router_path = backend / "chat" / "query_router.py"
    if router_path.is_file():
        text = router_path.read_text(encoding="utf-8", errors="replace")
        modes = []
        for name, val in _RE_QUERY_ROUTE.findall(text):
            if name.isupper() and val in ("direct", "rag", "hybrid", "agent", "mcp_tool"):
                modes.append(val)
        if modes:
            hints["routing_modes"] = list(dict.fromkeys(modes))

    try:
        from backend.skills.base import get_skills_metadata

        result.skills_metadata = get_skills_metadata()
    except Exception:
        result.skills_metadata = []

    result.implementation_hints = hints
    return result
