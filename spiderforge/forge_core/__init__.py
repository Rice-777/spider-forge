# -*- coding: utf-8 -*-
"""SpiderForge 生成的采集脚本的运行时内核。

只有标准库是硬依赖；requests / curl_cffi / httpx / lxml 都在用到时才导入，
所以只装了实际使用的那个引擎也能跑。

一份配置走完全程：

    from forge_core import build_fetcher, build_parser

    fetcher = build_fetcher(CONFIG)     # 按 CONFIG["engine"] 选实现
    parser = build_parser(CONFIG)       # 按 CONFIG["parse"]["mode"] 选实现
    rows = list(parser(fetcher()))
"""

from __future__ import annotations

from .config import (
    ATTR_LIKE,
    DEFAULT_HEADERS,
    DEFAULTS,
    ERROR_DOMAIN,
    ERROR_PROXY,
    ERROR_RENDER,
    ERROR_SEND,
    ERROR_STATUS,
    PAGE_DEFAULTS,
    PARSE_DEFAULTS,
    is_error,
    normalize_config,
    site_domain,
    url_host,
)
from .fetchers import (
    AsyncBaseFetcher,
    AsyncCurlCffiFetcher,
    AsyncHttpxFetcher,
    AsyncRequestsFetcher,
    BaseFetcher,
    CurlCffiFetcher,
    HttpxFetcher,
    PwrRenderFetcher,
    RequestsFetcher,
    build_async_fetcher,
    build_fetcher,
    random_useragent,
)
from .pager import page_configs
from .parsers import BaseParser, JsonParser, XPathParser, build_parser
from .report import brief, brief_line

__version__ = '0.1.0'

__all__ = [
    'ATTR_LIKE',
    'DEFAULT_HEADERS',
    'DEFAULTS',
    'PAGE_DEFAULTS',
    'PARSE_DEFAULTS',
    'ERROR_PROXY',
    'ERROR_SEND',
    'ERROR_STATUS',
    'ERROR_DOMAIN',
    'ERROR_RENDER',
    'is_error',
    'normalize_config',
    'site_domain',
    'url_host',
    'BaseFetcher',
    'AsyncBaseFetcher',
    'RequestsFetcher',
    'AsyncRequestsFetcher',
    'CurlCffiFetcher',
    'AsyncCurlCffiFetcher',
    'HttpxFetcher',
    'AsyncHttpxFetcher',
    'PwrRenderFetcher',
    'build_fetcher',
    'build_async_fetcher',
    'random_useragent',
    'page_configs',
    'brief',
    'brief_line',
    'BaseParser',
    'XPathParser',
    'JsonParser',
    'build_parser',
]
