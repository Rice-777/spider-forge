# -*- coding: utf-8 -*-
# -------------------------------------------------
# File:          exec_class.py
# IDE:           PyCharm
# Description:   执行 / 注入接口的入参模型
# Author:        Rice
# date:          2026/11/13
# -------------------------------------------------
"""执行相关接口的入参。

`code` 永远是「编辑框当前内容」：有值就用它，空串才回落到库里存的那份
（`code` 或 `detail_code`，由 `type` 决定）。
"""
from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from config import MAX_TIMEOUT

Kind = Literal['list', 'detail']


class ComposeIn(BaseModel):
    """POST /api/codes/{id}/compose：`code + config + params` 拼装。

    `config` 是 CstComposer 的配置（hooks / header / strict / blank），由前端从
    `GET /api/compose/ops` 拿到后**原样**带回来，不加任何平台键；
    `params` 单独一层，只用来替换 hook code 里的占位符。
    这里不做字段级约束，交给 `compose()` 和 CstComposer 校验。
    """

    code: str = ''
    config: dict[str, Any] = Field(default_factory=dict)
    # 只用来替换 config 里 hook code 的占位符，**不进 config**（config 保持原样给 CstComposer）
    params: dict[str, Any] = Field(default_factory=dict)

    # 不认识的顶层字段直接 422：旧的 `options` 传进来时宁可报错，
    # 也别静默当成「什么都不注入」
    model_config = ConfigDict(extra='forbid')


class RunIn(BaseModel):
    """POST /api/codes/{id}/run：跑一段代码，日志走 SSE。

    运行和拼装是两件事：run 拿到的已经是最终代码，只需要知道「读哪份代码」。
    所以这里不带 compose 的 config。
    """

    code: str = ''
    type: Kind = 'list'
    data_id: str | None = None          # 实时详情：这一行在 sf_data_raw 里的 _id
    timeout: int = Field(0, ge=0, le=int(MAX_TIMEOUT))

    # 用库里存的注入规则（`compose_list` / `compose_detail`）先注入再跑。
    # 默认 False = 维持老行为：前端已经把代码拼好了，服务端原样执行。
    # 前端只有在「选中的操作 == 库里存的那份」时才置 True，避免注入两次。
    apply_store_compose: bool = False
    # 注入时要的运行时参数（`{detail_url}` / `{data_id}` …），只在 apply_store_compose 时用
    params: dict[str, Any] = Field(default_factory=dict)


class RunTestIn(BaseModel):
    """POST /api/run/test：不依赖代码库，直接跑生成页带来的代码。"""

    code: str = ''
    timeout: int = Field(0, ge=0, le=int(MAX_TIMEOUT))
