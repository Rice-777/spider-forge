# -*- coding: utf-8 -*-
# -------------------------------------------------
# File:          ops_api.py
# IDE:           PyCharm
# Description:   运维与页面接口：四个页面、/demo 示例站、/api/meta、/api/config
# Author:        Rice
# date:          2026/11/13
# -------------------------------------------------
"""页面路由 + 运行时元信息。

页面都是 `static/*.html` 的原样投递（前端自己调 /api/*），
所以这里只有 FileResponse，没有模板渲染。
"""
from __future__ import annotations

import time

from fastapi import APIRouter, HTTPException, Response
from fastapi.responses import FileResponse, HTMLResponse

from config import (BASE_DIR, DEFAULT_TIMEOUT, ENGINE_LABELS, HEALTH_POLL,
                    MAX_CONCURRENCY, MAX_PREVIEW_BYTES, MAX_TIMEOUT,
                    PREVIEW_SLOTS, STATIC_DIR, worker_python)
from forge_core import DEFAULT_HEADERS, DEFAULTS
from forge_core import __version__ as CORE_VERSION
from ops.ops_demo import render as render_demo
from ops.ops_demo import render_detail
from store import es_health, store

ops_router = APIRouter(tags=['ops'])


def _page(name: str) -> FileResponse:
    # no-cache 不是不缓存，而是「每次都得回来问一句」：前端改完刷新即生效，
    # 也不会因为浏览器拿着旧页面而用上过期的链接参数
    return FileResponse(STATIC_DIR / name,
                        headers={'Cache-Control': 'no-cache, must-revalidate'})


@ops_router.get('/', include_in_schema=False)
async def index() -> FileResponse:
    """代码库首页：配置信息（配置/删除/计数）+ 采集数据（一条 url 一行）。"""
    return _page('index.html')


@ops_router.get('/list', include_in_schema=False)
async def list_page() -> FileResponse:
    """列表采集页（可视化配置生成）。和 /detail 成对：一个列表、一个详情。"""
    return _page('list.html')


@ops_router.get('/editor', include_in_schema=False)
async def editor_page() -> FileResponse:
    """编辑运行页：入库开关 + 运行/停止 + 数据预览。"""
    return _page('editor.html')


@ops_router.get('/detail', include_in_schema=False)
async def detail_page() -> FileResponse:
    """详情采集页。"""
    return _page('detail.html')


@ops_router.get('/readme', include_in_schema=False)
async def readme_page() -> FileResponse:
    """项目文档页：`?doc=detail` 看技术细节 DETAIL.md，默认看使用说明 README.md。"""
    return _page('readme.html')


@ops_router.get('/snippets', include_in_schema=False)
async def snippets_page() -> FileResponse:
    """代码片段库页：参考代码的增删改查 / 导入导出（数据在 ES `sf_snippets`）。"""
    return _page('snippets.html')


@ops_router.get('/auth-lib', include_in_schema=False)
async def auth_lib_page() -> FileResponse:
    """请求授权库页：登录信息 / Cookie / Token 等凭据的增删改查 / 导入导出（ES `sf_auth`）。"""
    return _page('auth_lib.html')


@ops_router.get('/api/readme', summary='项目文档（README.md / DETAIL.md，每次请求实时读盘）')
async def api_readme(response: Response, meta: int = 0, doc: str = 'readme') -> dict:
    """`doc=detail` 读技术细节 DETAIL.md，默认读使用说明 README.md；`meta=1` 只返回修改时间。"""
    doc_name = 'detail' if doc == 'detail' else 'readme'
    filename = 'DETAIL.md' if doc_name == 'detail' else 'README.md'
    # 文档在仓库根（与服务本体目录 spiderforge/ 同级）；容器镜像里 COPY 到了 /Spider/ 下，
    # 直接跑 `python spiderforge/run.py` 时则在 BASE_DIR.parent，两处都找一下
    path = BASE_DIR / filename
    if not path.exists():
        path = BASE_DIR.parent / filename
    if not path.exists():
        raise HTTPException(404, f'项目根目录下没有 {filename}')
    # 读到的一定是磁盘上的最新版本：页面刷新/轮询就能看到刚改的内容
    stat = path.stat()
    response.headers['Cache-Control'] = 'no-store'
    info = {'doc': doc_name, 'mtime': stat.st_mtime,
            'mtime_text': time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(stat.st_mtime)),
            'size': stat.st_size}
    if meta:
        return info
    info['text'] = path.read_text(encoding='utf-8')
    return info


@ops_router.get('/demo', summary='内置示例站（可翻页）')
async def demo_page(page: int = 1, count: int = 6, offset: int | None = None) -> HTMLResponse:
    """`?page=` / `?offset=&count=` 都认，用来试四种翻页。"""
    return HTMLResponse(render_demo(page=page, count=count, offset=offset))


@ops_router.get('/story/{story_id}', summary='内置示例详情页')
async def demo_story(story_id: str) -> HTMLResponse:
    html = render_detail(story_id)
    if html is None:
        raise HTTPException(404, '没有这条示例详情页')
    return HTMLResponse(html)


@ops_router.get('/api/health', summary='健康检查（前端用它判断 ES 是否可用）')
async def health() -> dict:
    """永远返回 200：应用活着就答 200，ES 的情况放在 body 里。

    这样前端能区分「后端没起来」（请求直接失败）和「后端起来了但 ES 挂了」
    （拿到 `es.ok = false`，显示提示条）。
    """
    # `health_poll` 是给前端 esstatus.js 的开关：关掉时它探测完这一次就不再轮询
    return {'app': 'ok', 'es': es_health(), 'health_poll': HEALTH_POLL}


@ops_router.get('/api/meta', summary='运行时元信息（首页顶栏用）')
async def meta() -> dict:
    return {
        'counts': store.counts(),
        'python': worker_python(),
        'max_concurrency': MAX_CONCURRENCY,
        'health_poll': HEALTH_POLL,
    }


@ops_router.get('/api/config', summary='生成器的默认值与可用引擎')
async def api_config() -> dict:
    return {
        'defaults': DEFAULTS,
        'default_headers': DEFAULT_HEADERS,
        'engines': list(ENGINE_LABELS),
        'core_version': CORE_VERSION,
        'default_timeout': DEFAULT_TIMEOUT,
        'max_timeout': MAX_TIMEOUT,
        'preview_slots': PREVIEW_SLOTS,
        'max_preview_bytes': MAX_PREVIEW_BYTES,
    }
