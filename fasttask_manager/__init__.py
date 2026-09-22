from .base_manager import BaseManager
from .manager import Manager

__all__ = ["BaseManager", "Manager", "AsyncManager"]


def __getattr__(name):
    """按需导入 AsyncManager。

    异步 Manager 依赖 httpx / tenacity（``pip install fasttask_manager[async]``），
    同步场景不需要。这里用 PEP 562 的模块级 ``__getattr__`` 延迟导入，
    保证只装 ``retry`` / ``requests`` 时 ``import fasttask_manager`` 依然可用。
    """
    if name == "AsyncManager":
        try:
            from .async_manager import AsyncManager
        except ImportError as error:
            raise ImportError(
                "AsyncManager 需要异步依赖 httpx 与 tenacity，"
                "请先安装：pip install fasttask_manager[async]"
            ) from error
        return AsyncManager
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
