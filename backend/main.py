"""
模块职责：
    FastAPI 应用组装与 ASGI 入口 `app`。

主要功能：
    - 注册中间件、挂载各 APIRouter；
    - 约定：聊天与上传走根路径（`/chat`、`/upload`），其余探测类接口走 `/api/*`。

上下游依赖：
    - 配置：`backend.core.config`、`backend.core.startup`；
    - 路由：`backend.api.*`。

启动::

    uvicorn backend.main:app --reload
"""

from __future__ import annotations

# 任意 cwd 启动 uvicorn 时，先从仓库根加载 .env
from backend.core.env_loader import ensure_project_env

ensure_project_env()

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from backend.api.chat import router as chat_router
from backend.api.health import router as health_router
from backend.api.memory import router as memory_router
from backend.api.self import router as self_router
from backend.api.tools import router as tools_router
from backend.api.upload import router as upload_router
from backend.core.config import get_settings
from backend.core.startup import lifespan

_settings = get_settings()

app = FastAPI(title=_settings.api_title, lifespan=lifespan)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(chat_router)
app.include_router(upload_router)
app.include_router(health_router, prefix="/api")
app.include_router(memory_router, prefix="/api")
app.include_router(self_router, prefix="/api")
app.include_router(tools_router, prefix="/api")
