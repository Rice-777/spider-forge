# -*- coding: utf-8 -*-
"""翻页：按 CONFIG["page"] 逐页产出配置副本。

四种常见方式：
- url    ：改地址（第 1 页用 CONFIG["url"]，之后用 url_template 里的 {n}）
- params ：改查询参数里的某个键（`?page=1/2/3…`）
- data   ：改请求体里的某个键
- offset ：偏移量分页，同时给 `offset` 和 `count`（`?offset=0&count=20`），
           offset = (页码 - 1) × 每页条数；`where` 决定写在查询参数还是请求体里

产出的配置带两个仅供日志用的字段：
- `_page`  ：当前页码；
- `_target`：这一页实际打到哪（params / data / offset 翻页时 URL 本身不变，
  直接打印 url 会每一页都一样，所以这里拼上变化的那些键）。
"""

from __future__ import annotations

from typing import Any, Iterator



def _describe(config: dict[str, Any], where: str, changes: dict[str, Any]) -> str:
    """一行「这一页请求了哪里」，只用于打印。"""
    url = str(config.get('url') or '')
    if not changes:
        return url
    pair = '&'.join(f'{key}={value}' for key, value in changes.items())
    if where == 'data':
        return f'{url} · 请求体 {pair}'
    return f"{url}{'&' if '?' in url else '?'}{pair}"


def page_configs(config: dict[str, Any]) -> Iterator[dict[str, Any]]:
    """按翻页配置逐页产出配置副本；没开翻页就原样产出一份。"""
    page = config.get('page') or {}
    if not page.get('enabled'):
        yield {**config, '_page': 1, '_target': str(config.get('url') or '')}
        return

    start = int(page.get('start') or 1)
    end = int(page.get('end') or start)
    step = int(page.get('step') or 1)
    if step <= 0:
        step = 1
    if end < start:
        end = start

    mode = str(page.get('mode') or 'params').lower()
    key = page.get('key') or 'page'
    template = page.get('url_template') or ''
    url_offset = int(page.get('offset') or 0)  # url 模板里的页码偏移

    # offset 模式：offset + count 这一对，写查询参数还是请求体由 where 决定
    where = str(page.get('where') or 'params').lower()
    offset_key = page.get('offset_key') or 'offset'
    count_key = page.get('count_key') or 'count'
    count = int(page.get('count') or 20)
    if count <= 0:
        count = 20

    for number in range(start, end + 1, step):
        current: dict[str, Any] = {**config, '_page': number}
        changes: dict[str, Any] = {}

        if mode == 'url':
            if not template:
                print('[pager] 没有 url_template，翻页不生效')
            elif number != start:
                # 第 1 页就是配置里的原地址；后面按模板替换
                current['url'] = template.replace('{n}', str(number + url_offset))

        elif mode == 'params':
            changes = {key: number}
            current['params'] = {**(config.get('params') or {}), **changes}

        elif mode == 'data':
            data = config.get('data')
            if isinstance(data, dict):
                changes = {key: number}
                current['data'] = {**data, **changes}
            elif data:
                print('[pager] data 不是 dict（原始 body），无法按字段翻页')

        elif mode == 'offset':
            changes = {offset_key: (number - 1) * count, count_key: count}
            if where == 'data':
                data = config.get('data')
                if isinstance(data, dict):
                    current['data'] = {**data, **changes}
                else:
                    print('[pager] data 不是 dict（原始 body），偏移量无法写进请求体')
                    changes = {}
            else:
                current['params'] = {**(config.get('params') or {}), **changes}

        current['_target'] = _describe(current, where if mode == 'offset' else mode, changes)
        yield current
