"""
RAG 子系统专用异常类型。

设计目的：
- 将「配置/依赖未就绪」「文档 IO」「向量库操作」等失败与通用 Exception 区分，
  便于上层（FastAPI 网关、批处理任务）做精细化重试、降级或告警。
- 本模块不依赖 LangChain / 向量库实现，避免循环 import。
"""


class RAGInitializationError(RuntimeError):
    """
    RAG 管线在装配阶段失败（例如缺少 OPENAI_API_KEY、Chroma 目录不可写）。

    典型触发点：`RAGConfig` 校验失败、`EmbeddingFactory.create` 参数非法、
    `VectorStoreService.create_or_load` 无法连接持久化目录等。
    """


class DocumentLoadError(RuntimeError):
    """
    文档加载失败：路径不存在、编码错误、扩展名不支持、DirectoryLoader 扫描异常等。

    注意：空目录返回 0 条文档通常不抛此异常；由调用方根据业务决定是否视为错误。
    """


class VectorStoreError(RuntimeError):
    """
    向量存储层失败：写入失败、集合损坏、检索超时、reset 过程中底层库抛错等。

    与「检索结果为空」不同：后者是合法结果，不应使用本异常。
    """
