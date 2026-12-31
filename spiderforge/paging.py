# -*- coding: utf-8 -*-
# -------------------------------------------------
# File:          paging.py
# IDE:           PyCharm
# Description:   列表接口的分页边界（limit / offset 的唯一校验处）
# Author:        Rice
# date:          2026/11/30
# -------------------------------------------------
"""分页参数校验。

以前 `limit` / `offset` 是裸 int，直接进 ES，于是：

    /api/codes?limit=-1        → 500  [size] parameter cannot be negative
    /api/data?offset=-5        → 500  [from] parameter cannot be negative
    /api/codes?limit=999999    → 500  Result window is too large

两个接口（codes / data）都用这里，口径保持一致：

- `LIMIT_DEFAULT` / `LIMIT_MAX` 交给 `Query(ge=1, le=LIMIT_MAX)`，越界由 FastAPI 回 422；
- `window()` 再挡一次 `offset + limit > ES 窗口`（`from + size` 超了就 400，不是 500）。

**为什么上限是 200 而不是更大**：页面一次最多显示 100 行，200 留一倍余量；
真正需要"全量导出"是另一个功能（`search_after` 游标），不该靠调大 limit 硬撑。
"""
from __future__ import annotations

from fastapi import HTTPException

from store.store_utils import MAX_RESULT_WINDOW

LIMIT_DEFAULT = 50
LIMIT_MAX = 200


def window(limit: int, offset: int, what: str = '') -> tuple[int, int]:
    """校验 `offset + limit` 是否还在 ES 的结果窗口内，返回原样的 (limit, offset)。

    超窗口时给 400 和一句能照做的话——而不是把 ES 的
    `Result window is too large, from + size must be less than or equal to [10000]`
    原样抛成 500。
    """
    if offset < 0:
        raise HTTPException(400, f'offset 不能是负数（收到 {offset}）')
    if offset + limit > MAX_RESULT_WINDOW:
        tail = f'（{what}）' if what else ''
        raise HTTPException(
            400,
            f'翻页超出上限：offset({offset}) + limit({limit}) 超过了 ES 的结果窗口 '
            f'{MAX_RESULT_WINDOW} 条{tail}。请加关键字 / 日期 / 配置筛选把范围缩小，'
            f'或用更小的 limit 从前面翻。')
    return limit, offset
