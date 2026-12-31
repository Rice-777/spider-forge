# -*- coding: utf-8 -*-
# -------------------------------------------------
# File:          forge_class.py
# IDE:           PyCharm
# Description:   生成 / 预览接口的入参模型
# Author:        Rice
# date:          2026/11/13
# -------------------------------------------------
"""生成 / 预览接口的请求模型：前端传什么就是什么，缺省值由 forge_core.DEFAULTS 兜底。"""
from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field


class FieldRule(BaseModel):
    name: str = ''
    label: str = ''
    expr: str = ''
    kind: Literal['text', 'attr', 'html'] = 'text'
    attr: str = ''
    many: bool = False


class FetchConfig(BaseModel):
    lib: Literal['requests', 'curl_cffi', 'httpx', 'pwr_render'] = 'requests'
    async_mode: bool = False
    impersonate: str = 'chrome'
    # pwr_render 专用：0 pure / 1 stealth / 2 customize / 3 undetected
    render_mode: int | None = None
    # 渲染服务地址（不传用 forge_core.DEFAULTS['pwr_url']；给 base 地址也会自动补 /renderer；支持逗号分隔 / list 多地址）
    pwr_url: str | list[str] | None = None
    # 自定义 Playwright 代码；空 = 用内置默认代码（goto + networkidle + ret_data.append html）
    pwr_code: str | None = None


class ParseConfig(BaseModel):
    mode: Literal['lxml', 'json', 'none'] = 'lxml'
    fields: list[FieldRule] = Field(default_factory=list)
    json_root: str = ''
    item_xpath: str = ''      # 数据容器：每个命中节点算一条记录
    abs_url: bool = True      # href 字段自动补成绝对地址


class PageConfig(BaseModel):
    """翻页：四种常见方式，url 模式只需要给一个「第 2 页地址」。"""

    enabled: bool = False
    mode: Literal['url', 'params', 'data', 'offset'] = 'params'
    start: int = 1
    end: int = 5  # 默认只看 5 页（遇到空页会提前停；批量采集时自己调大）
    step: int = 1
    key: str = 'page'
    sample: str = ''  # url 模式：第 2 页地址，用来反推模板
    # offset 模式：offset = (页码 - 1) × count，写在查询参数还是请求体
    where: Literal['params', 'data'] = 'params'
    offset_key: str = 'offset'
    count_key: str = 'count'
    count: int = 20


class GenerateRequest(BaseModel):
    """请求配置。默认值都在 config.DEFAULTS 里：前端不传就用默认。"""

    # 空着不给：以前默认 https://example.com，脚本调用方漏传 url 会悄悄生成一份
    # 「能跑但抓的是示例站」的代码；现在空 url 会出一条明确告警
    url: str = ''
    browser_url: str = ''
    method: Literal['GET', 'POST', 'PUT', 'PATCH', 'DELETE', 'HEAD'] = 'GET'
    fake_useragent: bool | None = None
    timeout: float | None = None
    verify: bool | None = None
    retries: int | None = None
    delay: float | None = None
    kind: Literal['list', 'detail'] = 'list'
    headers: dict[str, str] = Field(default_factory=dict)
    params: dict[str, str] = Field(default_factory=dict)
    cookies: dict[str, str] = Field(default_factory=dict)
    data: dict[str, Any] | str = Field(default_factory=dict)
    data_as_json: bool = True
    accept_different_domain: bool = False
    fetch: FetchConfig = Field(default_factory=FetchConfig)
    parse: ParseConfig = Field(default_factory=ParseConfig)
    page: PageConfig = Field(default_factory=PageConfig)

    # 兼容「内核形状」的配置：库里 `config_json` 存的就是 CONFIG 那份，而 CONFIG 把
    # `fields` 放在**顶层**（表单放在 `parse.fields`）。前端不会传这个键，加它只是为了
    # 让「拿 config_json 直接回灌 /api/generate」这条路走得通。
    fields: list[FieldRule] | None = None

    # 生成的 CONFIG 是否写全默认值：False（默认）= 只写偏离默认的键，代码更短；
    # True = 把 timeout / retries / delay 这些也写出来，方便拷走后手改。
    # 只影响**生成的文本**，不影响运行行为（运行期由 forge_core 的 DEFAULTS 兜底）。
    full: bool = False

    # 是否保留注释：False（默认）= 生成的代码里没有 `#` 注释，最精简；
    # True = 每行配置都带说明（前端「保留注释」勾选框）。同样只影响文本。
    comments: bool = False


class PreviewRequest(BaseModel):
    """「加载页面」的入参：就是生成脚本的那份配置，后端据此生成并执行代码。"""

    url: str
    browser_url: str = ''
    method: Literal['GET', 'POST', 'PUT', 'PATCH', 'DELETE', 'HEAD'] = 'GET'
    headers: dict[str, str] = Field(default_factory=dict)
    params: dict[str, str] = Field(default_factory=dict)
    cookies: dict[str, str] = Field(default_factory=dict)
    data: dict[str, Any] | str = Field(default_factory=dict)
    data_as_json: bool = True
    fake_useragent: bool = False
    fetch: FetchConfig = Field(default_factory=FetchConfig)
