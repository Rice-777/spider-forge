# -*- coding: utf-8 -*-
# -------------------------------------------------
# File:          __init__.py
# IDE:           PyCharm
# Description:   执行：临时代码注入 + 子进程流式执行
# Author:        Rice
# date:          2026/11/13
# -------------------------------------------------
"""`exec_router` 用**惰性**导入。

注入（`exec_compose_cst`）和起子进程（`proc`）都不依赖 Web；`exec_api` 才依赖 FastAPI。
惰性导入让「单独调注入 / 执行」不被 Web 栈拖累（见根目录 `forge_kit.py`）：

    from exec import exec_router              # 只有真要用路由时才加载 Web 层
    from exec.exec_compose_cst import compose  # 只用注入，零 Web 依赖
"""
from __future__ import annotations

__all__ = ['exec_router']


def __getattr__(name: str):
    if name == 'exec_router':
        from .exec_api import exec_router

        return exec_router
    raise AttributeError(f'module {__name__!r} has no attribute {name!r}')
