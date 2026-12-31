# -*- coding: utf-8 -*-
"""默认值、失败哨兵、配置归一化。

这个模块只用标准库，生成脚本与服务端共用同一份定义。
"""

from __future__ import annotations

import ipaddress
from typing import Any
from urllib.parse import urlsplit

UA_DESKTOP = (
    'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 '
    '(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36'
)

# 没有显式设置请求头时的兜底，避免被站点当成机器人
DEFAULT_HEADERS: dict[str, str] = {
    'User-Agent': UA_DESKTOP,
    'Accept-Language': 'zh-CN,zh;q=0.9,en;q=0.8',
}

# 请求默认参数：写进生成的 CONFIG，CONFIG 里没给时由这里兜底
DEFAULTS: dict[str, Any] = {
    'engine': 'requests',
    'timeout': 15.0,
    'verify_ssl': True,
    'retries': 3,
    # 每次请求（含重试）前的等待秒数：默认 0.1s，先把速度给足；
    # 真正批量采集时按目标站的承受度在配置里调大（这个默认值只是别一上来就猛冲）
    'delay': 0.1,
    # True 时每次请求随机 User-Agent（需要 fake-useragent，装不上会自动退回默认 UA）
    'fake_useragent': False,
    # 请求体是否按 json= 发送：False 则走 data=（表单）
    'data_as_json': True,
    # 详情是否允许跨主域链接（默认 False：主域和列表页不同就不发请求，返回 DomainError）。
    # 详情模板会把列表页 host 写到 CONFIG['_list_domain']，fetcher 比两者的「主域」。
    'accept_different_domain': False,
    # pwr_render（远程 Playwright 渲染引擎）：
    # 渲染模式: 0 pure / 1 stealth / 2 customize / 3 undetected
    'render_mode': 0,
    # browser_pwr_api 的渲染接口（默认指向本机；可配成 base 地址，fetcher 会补 /renderer；
    # 也可以写逗号分隔 / list 多个显式地址，多容器负载均衡请自行在 hook/代码里设置 pwr_url）
    'pwr_url': 'http://127.0.0.1:3333/renderer',
    # 自定义 Playwright 代码；为空时用内置默认代码（goto + networkidle + ret_data.append html）
    'pwr_code': '',
}

# 翻页默认值：`CONFIG["page"]` 里没给的键都取这里。
# 生成器按它判断「是否偏离默认」来决定写不写，`pager.py` 按它取缺省值 ——
# **只在这一个地方定义**，别在 pager 里再散落 `or "params"` 这类字面量。
PAGE_DEFAULTS: dict[str, Any] = {
    'mode': 'params',
    'start': 1,
    'step': 1,
    'key': 'page',
    'where': 'params',
    'offset_key': 'offset',
    'count_key': 'count',
    'count': 20,
}

# 解析默认值：`CONFIG["parse"]` 里没给的取这里
PARSE_DEFAULTS: dict[str, Any] = {
    'mode': 'lxml',
    'abs_url': True,
}

# 容易被当成「子元素」写进 XPath 的属性名：`/title`、`/href` 这种在 lxml 里取不到，
# 要么写成 `/@title`，要么把字段类型改成「取属性」。
# 生成器拿它做生成时的提醒，解析器拿它做运行时的兜底提示 —— **只在这里定义一次**。
ATTR_LIKE: frozenset[str] = frozenset({
    'href', 'src', 'title', 'alt', 'datetime', 'data-src', 'content', 'value', 'target',
})

# 采集失败的哨兵值：返回字符串而不是抛异常，调用方用 is_error 判断
ERROR_PROXY = 'ProxyError'
ERROR_SEND = 'RequestSendError'
ERROR_STATUS = 'StatusCodeError'
ERROR_DOMAIN = 'DomainError'
ERROR_RENDER = 'RenderError'


def is_error(value: Any) -> bool:
    """判断采集结果是不是失败哨兵。"""
    return isinstance(value, str) and value.startswith(
        (ERROR_PROXY, ERROR_SEND, ERROR_STATUS, ERROR_DOMAIN, ERROR_RENDER))


# 常见两段公共后缀：取主域（注册域）时要连最后三节一起保留
_TWO_PART_SUFFIXES = frozenset({
    'com.cn', 'net.cn', 'org.cn', 'gov.cn', 'edu.cn', 'ac.cn', 'mil.cn',
    'com.hk', 'net.hk', 'org.hk', 'gov.hk', 'edu.hk',
    'com.tw', 'net.tw', 'org.tw', 'gov.tw', 'edu.tw',
    'co.jp', 'ne.jp', 'or.jp', 'go.jp', 'ac.jp', 'ed.jp',
    'co.uk', 'org.uk', 'ac.uk', 'gov.uk', 'me.uk',
    'com.au', 'net.au', 'org.au', 'edu.au', 'gov.au',
})


def url_host(value: Any) -> str:
    """从 URL 或 host（可带端口/路径）里取小写 host；取不到返回 ''。"""
    raw = str(value or '').strip()
    if not raw:
        return ''
    if '://' in raw:
        host = urlsplit(raw).hostname or ''
    else:
        host = raw.split('/', 1)[0].split('?', 1)[0].split('#', 1)[0]
        if '@' in host:
            host = host.rsplit('@', 1)[-1]
        # host:port（IPv6 的多个冒号不动）
        if host.count(':') == 1:
            host = host.split(':', 1)[0]
    return host.strip().lower().rstrip('.')


def site_domain(value: Any) -> str:
    """主域（注册域）：`api.xxx.com` → `xxx.com`；处理 `.gov.cn` 这类两段后缀和 IP。

    同一个主域的子域（`www.xxx.com` / `api.xxx.com` / `m.xxx.com`）算同站。
    """
    host = url_host(value)
    if not host:
        return ''
    try:
        ipaddress.ip_address(host)
        return host
    except ValueError:
        pass
    parts = host.split('.')
    if len(parts) <= 2:
        return host
    if '.'.join(parts[-2:]) in _TWO_PART_SUFFIXES:
        return '.'.join(parts[-3:]) if len(parts) >= 3 else host
    return '.'.join(parts[-2:])


def normalize_config(config: dict[str, Any] | None = None) -> dict[str, Any]:
    """补全缺省项，返回新对象（不改调用方传进来的 CONFIG）。"""
    merged: dict[str, Any] = {**DEFAULTS, **(config or {})}
    merged['url'] = merged.get('url') or ''
    merged['method'] = str(merged.get('method') or 'GET').upper()
    merged['headers'] = dict(merged.get('headers') or {})
    merged['params'] = dict(merged.get('params') or {})
    # Cookie 也算请求头的一部分：给了 dict 就由 fetcher 拼成 Cookie 头
    merged['cookies'] = dict(merged.get('cookies') or {})
    # 请求体：dict（json= / data=）或 str（原始 body）
    data = merged.get('data')
    merged['data'] = data if isinstance(data, str) else dict(data or {})
    merged['data_as_json'] = bool(merged.get('data_as_json', True))
    # 兼容两种写法：verify_ssl（脚本里）和 verify（页面接口里）
    if 'verify_ssl' not in (config or {}) and 'verify' in (config or {}):
        merged['verify_ssl'] = bool(config['verify'])
    return merged


def full_fields(fields: list[dict[str, Any]] | None) -> list[dict[str, Any]]:
    """把字段规则补成完整形态：`kind` / `attr` / `many` / `label` 都显式写出来。

    记录里的 `fields` 用它 —— 单看一条数据就知道每个字段是「取文字还是取属性、
    是不是多值」，不用回头对照默认值猜。键顺序和生成页的「完整配置」一致。

    没写 expr 的字段照旧丢掉（解析器本来也不会用），只保留真正参与解析的。
    """
    out: list[dict[str, Any]] = []
    for index, field in enumerate(fields or [], start=1):
        if not isinstance(field, dict):
            continue
        expr = str(field.get('expr') or '').strip()
        if not expr:
            continue
        out.append({
            'name': str(field.get('name') or f'field_{index}').strip(),
            'label': str(field.get('label') or '').strip(),
            'expr': expr,
            'kind': str(field.get('kind') or 'text').strip(),
            'attr': str(field.get('attr') or '').strip(),
            'many': bool(field.get('many')),
        })
    return out


def full_config(config: dict[str, Any] | None = None) -> dict[str, Any]:
    """`normalize_config` 之后再补上 `page` / `parse` / `fields` 的细节。

    入库那条记录的 `payload.config` 用它：单看这条数据就知道「当时全部可调项是什么」，
    不用回头对照 DEFAULTS / PAGE_DEFAULTS / PARSE_DEFAULTS 去猜哪些是缺省。
    生成脚本里的 CONFIG 只写偏离默认的键（那是给人改的），两者用途不同，别混。
    """
    merged = normalize_config(config)
    # page 没配过时也要有 enabled，否则「完整」就成了假象：看不出到底翻没翻页
    merged['page'] = {'enabled': False, **PAGE_DEFAULTS, **(merged.get('page') or {})}
    merged['parse'] = {**PARSE_DEFAULTS, **(merged.get('parse') or {})}
    merged['fields'] = full_fields(merged.get('fields'))
    return merged
