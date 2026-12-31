# -*- coding: utf-8 -*-
"""解析结果的「一行速览」：标题 / 链接 / 时间。

逐页打印时用它，方便肉眼核对每页抓到的内容对不对。
字段名千变万化，这里按关键词猜（title / url / time …），猜不到就退回第一条
非空字段，任何情况下都不抛异常——打印只是辅助，不能影响采集本身。
"""

from __future__ import annotations

import re
from datetime import datetime
from typing import Any


# 先按精确字段名找，再退化成「字段名里含有关键词」
_TITLE_NAMES = ('title', 'name', '标题', '名称')
_TITLE_WORDS = ('title', 'name', '标题', '名称')

_URL_NAMES = ('url', 'detail_url', 'link', 'href', '链接', '地址')
_URL_WORDS = ('url', 'link', 'href', '链接', '地址')

_TIME_NAMES = ('release_time', 'publish_time', 'pub_time', 'datetime', 'date', 'time', '发布时间', '时间')
_TIME_WORDS = ('time', 'date', 'publish', 'release', '时间')


def _text(value: Any) -> str:
    """标量转成一行文本；列表按 ` / ` 拼起来（many=True 的字段）。"""
    if value is None:
        return ''
    if isinstance(value, (list, tuple)):
        parts = [t for t in (_text(item) for item in value) if t]
        return ' / '.join(parts)
    return re.sub(r"\s+", ' ', str(value)).strip()


def _pick(row: dict[str, Any], names: tuple[str, ...], words: tuple[str, ...]) -> str:
    """按字段名挑一个值：先精确匹配 names，再按 words 模糊匹配。"""
    lowered = {str(key).lower(): key for key in row}
    for name in names:
        if name in lowered:
            text = _text(row[lowered[name]])
            if text:
                return text
    for lower, key in lowered.items():
        if any(word in lower for word in words):
            text = _text(row[key])
            if text:
                return text
    return ''


def brief(row: Any) -> tuple[str, str, str]:
    """从一条记录里取出（标题, 链接, 时间），取不到的用 `-` 占位。"""
    if not isinstance(row, dict):
        return _text(row) or '-', '-', '-'
    # 解析器的统一出口是 {fields, config}：字段在 fields 里，摊平一层再取。
    # 直接传平铺字段的调用也照样能用，所以这里不要求调用方改成 row['fields']。
    inner = row.get('fields')
    if isinstance(inner, dict):
        row = inner
    title = _pick(row, _TITLE_NAMES, _TITLE_WORDS)
    url = _pick(row, _URL_NAMES, _URL_WORDS)
    when = _pick(row, _TIME_NAMES, _TIME_WORDS)
    return title or '-', url or '-', when or '-'


# 标题基本不截断：日志是给人核对数据的，46 字截断会让人以为入库的标题也不全（踩过）。
# 留一个很高的上限只是兜住异常数据，正常标题（几十字）会完整显示。
_MAX_TITLE = 400
_MAX_URL = 86


def _clip(text: str, limit: int) -> str:
    """太长的字段截断，避免一行被一个超长链接撑爆。"""
    return text if len(text) <= limit else text[: limit - 1] + '…'


def _when(text: str) -> str:
    """10 / 13 位纯数字当 Unix 时间戳转成本地时间；不像时间戳就原样返回。"""
    if text.isdigit() and len(text) in (10, 13):
        try:
            stamp = int(text[:10]) if len(text) == 13 else int(text)
            return datetime.fromtimestamp(stamp).strftime('%Y-%m-%d %H:%M')
        except (ValueError, OSError, OverflowError):
            return text
    return text


def brief_line(row: Any, sep: str = ' | ') -> str:
    """一行速览：`标题 | 链接 | 时间`（超长字段会截断，时间戳会转成时间）。"""
    title, url, when = brief(row)
    return sep.join((_clip(title, _MAX_TITLE), _clip(url, _MAX_URL), _when(when)))
