# -*- coding: utf-8 -*-
# -------------------------------------------------
# File:          __init__.py
# IDE:           PyCharm
# Description:   生成：可视化配置 → 采集脚本
# Author:        Rice
# date:          2026/11/13
# -------------------------------------------------
"""`forge_router` 用**惰性**导入。

生成器（`forge_utils`）本身是纯函数，不依赖 Web；但 `forge_api` 要 FastAPI + Pydantic。
如果在这里 import router，那么「只想调生成器」的场景（`forge_kit.py` / 独立脚本）也会被迫
加载整个 Web 栈。PEP 562 的模块级 `__getattr__` 让两件事互不牵连：

    from forge import forge_router     # 只有真要用路由时才加载 Web 层
    from forge.forge_utils import generate   # 只用生成器，零 Web 依赖
"""
from __future__ import annotations

__all__ = ['forge_router']


def __getattr__(name: str):
    if name == 'forge_router':
        from .forge_api import forge_router

        return forge_router
    raise AttributeError(f'module {__name__!r} has no attribute {name!r}')
