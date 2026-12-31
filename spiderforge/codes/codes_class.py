# -*- coding: utf-8 -*-
# -------------------------------------------------
# File:          codes_class.py
# IDE:           PyCharm
# Description:   代码库的入参模型 + body 归一化（给脚本 / AI 调用）
# Author:        Rice
# date:          2026/11/13
# -------------------------------------------------
"""代码库接口的入参。

字段分三层，各管一件事：

| 字段 | 是什么 | 谁维护 |
|---|---|---|
| `code_list` / `code_detail` | 生成器产出的**原始代码**（未注入） | 用户（可手改） |
| `compose_list` / `compose_detail` | 运行时**注入规则**（CstComposer 配置的 JSON 文本） | 用户（从预设改） |
| `config_list` / `config_detail` | 生成时的**完整配置**（生成页「完整配置」那份），只记「来路」 | 平台 |

配置快照与代码不强制同步：以代码为运行事实，配置只是「这份代码当初是怎么配出来的」。
列表和详情**各存一份**（2026-12-08 之前共用一个 `config_json`，两页互相覆盖）。

`POST /api/codes` 除了页面用的 JSON，还要能被脚本直接调（AI 生成代码、人工批量导入），
所以 body 支持三种形态，由 `normalize_body()` 统一成 `CodeIn`：

| Content-Type | body | 归成 |
|---|---|---|
| `application/json` | `{"name": "x", "code_list": "..."}` | 原样 |
| `application/json` | `"print(1)"`（纯字符串） | `{"code_list": "print(1)"}` |
| `text/plain` / 其它 | `print(1)`（整个 body） | `{"code_list": "print(1)"}` |

元信息（`name` / `kind`）嫌写在 body 里麻烦，也可以走 query：

    POST /api/codes?name=某站列表            （body 直接是 .py 内容）
    POST /api/codes?kind=detail              （body 落到 code_detail）

`name` 是必填的：它同时是这份配置的唯一标识（`_id = sha256(name)`）。
"""
from __future__ import annotations

import json
import re
from typing import Any, Literal

from pydantic import BaseModel, field_validator

Kind = Literal['list', 'detail']

# 名称是主键（sha256(名称)），所以必须可预期：中文 / 字母 / 数字 / 下划线 / 短横线 / 点
NAME_RE = re.compile(r"^[\u4e00-\u9fa5A-Za-z0-9_.\-]{1,64}$")
NAME_RULE = ('名称只能用中文、字母、数字、下划线、短横线、点（1~64 字符），'
             '不能有空格或其它特殊字符')


def check_name(name: str) -> str:
    """校验并返回名称；不合法抛 ValueError（调用方转成 400）。"""
    text = (name or '').strip()
    if not text:
        raise ValueError('请提供名称（名称是配置的唯一标识）')
    if not NAME_RE.match(text):
        raise ValueError(NAME_RULE)
    return text


def check_interval(value: object) -> int:
    """校验采集间隔（秒）：整数，60 ~ 2592000（30 天）；不合法抛 ValueError。"""
    if value is None or value == '':
        raise ValueError('采集间隔不能为空')
    if isinstance(value, bool):
        raise ValueError('采集间隔必须是整数秒（60 ~ 2592000）')
    text = str(value).strip()
    digits = text[1:] if text[:1] in '+-' else text
    if not digits.isdigit():
        raise ValueError(f'采集间隔必须是整数秒，收到 {value!r}')
    number = int(text)
    if number < 60 or number > 30 * 24 * 3600:
        raise ValueError('采集间隔需在 60 ~ 2592000 秒之间（最少 60 秒，最多 30 天）')
    return number


class CodeIn(BaseModel):
    """`POST /api/codes` 与 `PUT /api/codes/{id}` 的入参（都是部分字段更新）。"""

    name: str | None = None          # 配置名称，同时是唯一标识（_id = sha256(名称)）
    # 生成脚本时的完整配置（记来路）：列表 / 详情各一份，以前共用一个 `config_json`
    # 导致两页互相覆盖。**入库时统一成对象**（ES 里也是 object），这层容忍传 JSON 文本。
    # 不传也行：入库时会从代码里的 `CONFIG` 字面量自动取（见 codes_api._fill_config_from_code），
    # 取不到就 400 —— 除非显式给 allow_no_config。
    config_list: dict[str, Any] | str | None = None
    config_detail: dict[str, Any] | str | None = None
    # 已改名（2026-12-08）。留着这个键只为把"用了旧名"明确报成 400 ——
    # 否则 pydantic 会悄悄丢掉，保存成功但配置没存，最难查。
    config_json: Any = None
    code_list: str | None = None     # 列表代码（原始，未注入）
    code_detail: str | None = None   # 详情代码（原始，未注入）
    # 注入规则（CstComposer 配置）。和配置快照一样：**入库统一成对象**，这边容忍 JSON 文本
    compose_list: dict[str, Any] | str | None = None
    compose_detail: dict[str, Any] | str | None = None
    kind: Kind | None = None         # 便捷字段：kind=detail 时把 body 落的代码挪到 detail
    # 代码里没有 CONFIG 时是否放行。默认 False（400）—— 手写脚本要入库就显式开这个，
    # 因为「config 悄悄存成 {}」正是这次要堵的坑。
    allow_no_config: bool = False

    # ---- 元信息（不影响运行，只用于说明 / 分类 / 批量开关）----
    note: str | None = None          # 备注：这份配置是干嘛的、有什么坑
    tags: list[str] | None = None    # 标签：便于归类 / 查询（keyword 数组）
    enabled: bool | None = None      # 是否启用：批量运行的开关
    interval: int | None = None      # 采集间隔（秒）：60 ~ 2592000，默认 3600（1 小时）

    @field_validator('interval', mode='before')
    @classmethod
    def _check_interval(cls, value):
        """采集间隔：整数秒，60 ~ 2592000（30 天）。None / 空串表示这次不改 / 用默认。"""
        if value is None or value == '':
            return None
        return check_interval(value)

    @field_validator('tags', mode='before')
    @classmethod
    def _normalize_tags(cls, value):
        """标签统一成 `["a", "b"]`：也接受逗号分隔的字符串，去空、去重、保序。"""
        if value is None:
            return None
        if isinstance(value, str):
            value = value.split(',')
        if not isinstance(value, (list, tuple)):
            raise ValueError('tags 必须是字符串数组（或逗号分隔的字符串）')
        out: list[str] = []
        for item in value:
            text = str(item).strip()
            if text and text not in out:
                out.append(text)
        return out


def normalize_body(raw: bytes, content_type: str,
                   query: dict[str, Any] | None = None) -> CodeIn:
    """把请求 body（+ query）归一化成 CodeIn；非法输入抛 ValueError。"""
    ctype = (content_type or '').lower()
    if 'application/json' in ctype:
        try:
            data = json.loads(raw.decode('utf-8'))
        except Exception as exc:  # noqa: BLE001 —— 报文坏了什么都能抛
            raise ValueError(f'JSON 解析失败: {exc}') from exc
        if isinstance(data, str):
            data = {'code_list': data}
        if not isinstance(data, dict):
            raise ValueError('body 必须是 JSON 对象或纯代码字符串')
    else:
        data = {'code_list': raw.decode('utf-8', 'replace')}

    # query 只补 body 里没写的字段，别覆盖显式值
    for key, value in (query or {}).items():
        if value not in (None, '') and key not in data:
            data[key] = value

    if 'config_json' in data:      # 已改名：明确报错，别静默丢掉
        raise ValueError('config_json 已改名为 config_list / config_detail，旧字段不再支持')

    item = CodeIn(**data)
    if item.name is not None:
        item.name = check_name(item.name)
    # 配置快照 / 注入规则统一处理：
    # 字符串 → 解析成对象（空串算 `{}`）；解析不了或不是对象 → 400，别把坏数据写进 object 字段。
    for key in ('config_list', 'config_detail', 'compose_list', 'compose_detail'):
        value = getattr(item, key)
        if value is None:
            continue
        if isinstance(value, str):
            text = value.strip()
            if not text:
                setattr(item, key, {})
                continue
            try:
                value = json.loads(text)
            except ValueError as exc:
                raise ValueError(f'{key} 必须是对象或 JSON 文本：{exc}') from exc
        if not isinstance(value, dict):
            raise ValueError(f'{key} 必须是 JSON 对象（不能是数组或标量）')
        setattr(item, key, value)
    # `?kind=detail` 是"这次给的是详情代码"的便捷写法：把 body 里的代码挪到 detail
    if item.kind == 'detail' and item.code_detail is None and item.code_list:
        item.code_detail, item.code_list = item.code_list, None
    return item
