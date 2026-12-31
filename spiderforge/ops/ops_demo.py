# -*- coding: utf-8 -*-
# -------------------------------------------------
# File:          ops_demo.py
# IDE:           PyCharm
# Description:   内置示例站：列表分页（/demo）+ 详情页（/story/<id>）
# Author:        Rice
# date:          2026/11/13
# -------------------------------------------------
"""内置示例页：把 `static/demo.html` 里的文章按页切出来。

`/demo` 就是那个「可翻页的示例站」——`page` / `count` / `offset` 都认，
浏览器的预览窗口、生成的脚本（URL / params / data / offset 四种翻页）都能直接拿它验证。
不带参数时返回第 1 页，和静态的 `/static/demo.html` 内容一致。
"""

from __future__ import annotations

import math
import re

from config import STATIC_DIR

DEFAULT_COUNT = 6     # 一页几条（静态页里正好 18 条，默认 3 页）
MAX_COUNT = 60
ARTICLES = re.compile(r'<article class="story".*?</article>', re.DOTALL)
FEED_OPEN = '<section id="feed">'
NAV_OPEN = '<nav class="pager">'
NAV_CLOSE = '</nav>'


def _parts() -> tuple[str, str, str, list[str]]:
    """拆成：feed 之前的头 / `</section>` 到 nav 之间的中段 / nav 之后的尾 / 全部文章块。"""
    text = (STATIC_DIR / 'demo.html').read_text(encoding='utf-8')
    head_end = text.index(FEED_OPEN) + len(FEED_OPEN)
    head = text[:head_end]
    body = text[head_end:]
    nav_start = body.index(NAV_OPEN)
    nav_end = body.index(NAV_CLOSE, nav_start) + len(NAV_CLOSE)
    feed_and_between = body[:nav_start]
    between = feed_and_between[feed_and_between.index('</section>'):]
    return head, between, body[nav_end:], ARTICLES.findall(feed_and_between)


def _nav(current: int, pages: int, count: int) -> str:
    """页码导航：最多 7 个数字，带上一页 / 下一页。"""
    def link(number: int, text: str | None = None, on: bool = False) -> str:
        cls = ' class="on"' if on else ''
        return f'<a{cls} href="?page={number}&amp;count={count}">{text or number}</a>'

    if pages <= 7:
        numbers = list(range(1, pages + 1))
    else:
        first = max(1, min(current - 3, pages - 6))
        numbers = list(range(first, first + 7))

    items: list[str] = []
    if current > 1:
        items.append(link(current - 1, '← 上一页'))
    items += [link(n, on=n == current) for n in numbers]
    if current < pages:
        items.append(link(current + 1, '下一页 →'))
    return ''.join(items)


def render(page: int = 1, count: int = DEFAULT_COUNT, offset: int | None = None) -> str:
    """渲染第 N 页；给了 offset 就按 offset 取（和生成的脚本一一对应）。"""
    head, between, tail, stories = _parts()
    size = max(1, min(int(count or DEFAULT_COUNT), MAX_COUNT))
    total = len(stories)
    start = (max(1, int(page or 1)) - 1) * size if offset is None else max(0, int(offset))
    chunk = stories[start : start + size]
    pages = max(1, math.ceil(total / size))
    return (
        head
        + "\n\n"
        + "\n\n".join(chunk)
        + "\n"
        + between
        + NAV_OPEN
        + _nav(start // size + 1, pages, size)
        + NAV_CLOSE
        + tail
    )


# --------------------------------------------------------------------------- #
# 详情页示例：/story/<id>
# --------------------------------------------------------------------------- #
STORY_ID = re.compile(r'data-id="(\d+)"')
STORY_TITLE = re.compile(r'<a href="([^"]+)">([^<]+)</a>')
STORY_SUMMARY = re.compile(r'<p class="story-summary">([^<]+)</p>')
STORY_AUTHOR = re.compile(r'<span class="author">([^<]+)</span>')
STORY_TIME = re.compile(r'<time class="date" datetime="([^"]+)">([^<]+)</time>')
STORY_TAG = re.compile(r'<span class="tag">([^<]+)</span>')

DETAIL_CSS = """
  :root { color-scheme: light; }
  * { box-sizing: border-box; }
  body { margin:0; padding:32px 24px 60px; background:#f6f7fb; color:#16181d;
         font-family:"PingFang SC","Microsoft YaHei",system-ui,sans-serif; line-height:1.75; }
  .wrap { max-width:760px; margin:0 auto; }
  .back { color:#6b7280; font-size:13px; text-decoration:none; }
  .back:hover { color:#2f5cff; }
  .article-title { font-size:26px; line-height:1.4; margin:14px 0 10px; letter-spacing:.3px; }
  .article-meta { display:flex; align-items:center; gap:12px; font-size:13px; color:#6b7280;
                  padding-bottom:14px; border-bottom:1px solid #e2e5ec; }
  .article-meta .author { color:#2f5cff; font-weight:600; }
  .tag { background:#eef1f8; border-radius:999px; padding:2px 10px; font-size:12px; }
  .article-body { margin-top:20px; font-size:15.5px; color:#28303d; }
  .article-body p { margin:0 0 16px; }
  .attach-row { margin:26px 0 0; font-size:14px; }
  .attach { color:#2f5cff; text-decoration:none; }
  .attach:hover { text-decoration:underline; }
  .foot { margin-top:34px; color:#9aa3b2; font-size:12px; }
"""

DETAIL_HTML = """<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<title>{title} · 星港日报</title>
<style>{css}</style>
</head>
<body>
<div class="wrap">
  <a class="back" href="/demo">← 返回列表</a>
  <h1 class="article-title">{title}</h1>
  <div class="article-meta">
    <span class="author">{author}</span>
    <time class="pubtime" datetime="{iso}">{label}</time>
    <span class="tag">{tag}</span>
  </div>
  <div class="article-body">
    <p>{summary}</p>
    <p>（示例正文）这条详情页专门用来试字段规则：标题取 h1、时间取 time、正文取整段 div，
       附件取正文末尾的 a 标签。XPath 写错时，生成脚本会打印「没解析出字段」。</p>
    <p>（示例正文）真实的详情页往往还有作者、来源、责任编辑、上一篇 / 下一篇等结构，
       这一页只保留最典型的三块，方便对照着配。采集时同样建议控制频率，别给站点添压力。</p>
  </div>
  <p class="attach-row"><a class="attach" href="/files/{sid}.pdf">附件：{title}.pdf</a></p>
  <p class="foot">星港日报 · 示例详情页 · 数据仅用于演示</p>
</div>
</body>
</html>
"""


def _stories() -> list[dict[str, str]]:
    """把 demo.html 里的文章块拆成结构化数据（详情页渲染用）。"""
    out: list[dict[str, str]] = []
    for block in ARTICLES.findall((STATIC_DIR / 'demo.html').read_text(encoding='utf-8')):
        sid = STORY_ID.search(block)
        title = STORY_TITLE.search(block)
        summary = STORY_SUMMARY.search(block)
        author = STORY_AUTHOR.search(block)
        when = STORY_TIME.search(block)
        tag = STORY_TAG.search(block)
        if not (sid and title and when):
            continue
        out.append(
            {
                'id': sid.group(1),
                'href': title.group(1),
                'title': title.group(2),
                'summary': summary.group(1) if summary else '',
                'author': author.group(1) if author else '',
                'iso': when.group(1),
                'label': when.group(2),
                'tag': tag.group(1) if tag else '',
            }
        )
    return out


def render_detail(story_id: str) -> str | None:
    """按 id 渲染一条详情页；找不到就返回 None。"""
    for story in _stories():
        if story['id'] == str(story_id):
            return DETAIL_HTML.format(css=DETAIL_CSS, sid=story['id'], **story)
    return None
