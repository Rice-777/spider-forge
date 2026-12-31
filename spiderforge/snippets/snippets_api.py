# -*- coding: utf-8 -*-
# -------------------------------------------------
# File:          snippets_api.py
# IDE:           PyCharm
# Description:   代码片段库接口：CRUD + JSON 导入导出（独立索引 sf_snippets）
# Author:        rice
# date:          2026/12/17 18:05
# -------------------------------------------------
"""代码片段库接口。

只给 editor / snippets 页面用，跟配置、采集数据完全无关：

- `_id` 用 ES 自动生成（允许同名多条，不用名称做主键）；
- 字段就 5 个：`title` / `content` / `note` / `tags` / `lang`；
- 导入导出都是 JSON（数组，元素同上面 5 个字段）；导入只新增、不覆盖存量。
"""
from __future__ import annotations

import json
from datetime import datetime

from fastapi import APIRouter, HTTPException, Query, Request, Response
from pydantic import BaseModel, Field

import paging
from store import store

snippets_router = APIRouter(prefix='/api/snippets', tags=['snippets'])

MAX_IMPORT_BYTES = 8 * 1024 * 1024
ALLOWED_LANGS = ('python', 'javascript', 'text')


class SnippetIn(BaseModel):
    title: str = Field(..., description='片段标题（必填）')
    content: str = Field('', description='代码正文')
    note: str = Field('', description='说明 / 适用场景')
    tags: list[str] = Field(default_factory=list, description='标签数组')
    lang: str = Field('python', description='高亮语言：python / javascript / text')


def _clean(data: dict) -> dict:
    """统一清洗：去空白、标签去空去重、语言兜底。标题为空抛 400。"""
    title = str(data.get('title') or '').strip()
    if not title:
        raise HTTPException(400, '标题不能为空')
    raw_tags = data.get('tags') or []
    if isinstance(raw_tags, str):
        raw_tags = raw_tags.split(',')
    tags = list(dict.fromkeys(
        str(t).strip() for t in raw_tags if str(t).strip()))
    lang = str(data.get('lang') or 'python').strip().lower()
    if lang not in ALLOWED_LANGS:
        lang = 'text'
    return {
        'title': title,
        'content': str(data.get('content') or ''),
        'note': str(data.get('note') or '').strip(),
        'tags': tags,
        'lang': lang,
    }


@snippets_router.get('', summary='片段列表（不返回代码正文）')
async def list_snippets(keyword: str = '', tag: str = '',
                        limit: int = Query(paging.LIMIT_DEFAULT, ge=1, le=paging.LIMIT_MAX),
                        offset: int = Query(0, ge=0)) -> dict:
    paging.window(limit, offset, '代码片段')
    return store.list_snippets(keyword, tag, limit, offset)


@snippets_router.get('/export', summary='导出全部片段（JSON 文件下载）')
async def export_snippets() -> Response:
    rows = store.export_snippets()
    body = json.dumps(rows, ensure_ascii=False, indent=2)
    stamp = datetime.now().strftime('%Y%m%d_%H%M')
    return Response(
        body.encode('utf-8'),
        media_type='application/json; charset=utf-8',
        headers={
            'Content-Disposition': f'attachment; filename="spiderforge_snippets_{stamp}.json"',
            'Cache-Control': 'no-store',
        })


@snippets_router.post('/import', summary='导入片段（JSON 数组，逐条新增）')
async def import_snippets(request: Request) -> dict:
    raw = await request.body()
    if not raw:
        raise HTTPException(400, '文件是空的')
    if len(raw) > MAX_IMPORT_BYTES:
        raise HTTPException(400, f'文件太大（{len(raw) // 1024} KB，'
                                 f'上限 {MAX_IMPORT_BYTES // 1024} KB）')
    try:
        data = json.loads(raw.decode('utf-8-sig'))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise HTTPException(400, f'不是合法的 JSON：{exc}') from exc
    if isinstance(data, dict) and isinstance(data.get('items'), list):
        data = data['items']
    if not isinstance(data, list):
        raise HTTPException(400, 'JSON 顶层应是数组（每条一个片段），或 {"items": [...]}')

    valid: list[dict] = []
    failed: list[dict] = []
    for index, item in enumerate(data, start=1):
        if not isinstance(item, dict):
            failed.append({'index': index, 'title': '', 'why': '不是对象'})
            continue
        try:
            valid.append(_clean(item))
        except HTTPException as exc:
            failed.append({'index': index, 'title': str(item.get('title') or ''), 'why': exc.detail})
    imported = store.import_snippets(valid) if valid else 0
    return {'ok': True, 'total': len(data), 'imported': imported, 'failed': failed}


@snippets_router.post('', summary='新建片段（ES 自动生成 _id）')
async def create_snippet(payload: SnippetIn) -> dict:
    data = _clean(dict(payload))
    sid = store.create_snippet(data)
    return {'ok': True, 'id': sid, 'item': store.get_snippet(sid)}


@snippets_router.get('/{snippet_id}', summary='取一条片段（含代码正文）')
async def get_snippet(snippet_id: str) -> dict:
    row = store.get_snippet(snippet_id)
    if not row:
        raise HTTPException(404, '片段不存在')
    return row


@snippets_router.put('/{snippet_id}', summary='更新一条片段')
async def update_snippet(snippet_id: str, payload: SnippetIn) -> dict:
    data = _clean(dict(payload))
    row = store.update_snippet(snippet_id, data)
    if not row:
        raise HTTPException(404, '片段不存在')
    return {'ok': True, 'item': row}


@snippets_router.delete('/{snippet_id}', summary='删除一条片段')
async def delete_snippet(snippet_id: str) -> dict:
    if not store.delete_snippet(snippet_id):
        raise HTTPException(404, '片段不存在')
    return {'ok': True}
