# -*- coding: utf-8 -*-
# -------------------------------------------------
# File:          auth_lib_api.py
# IDE:           PyCharm
# Description:   请求授权库接口：CRUD + JSON 导入导出（独立索引 sf_auth）
# Author:        rice
# date:          2026/12/17 23:45
# -------------------------------------------------
"""请求授权库（`sf_auth`）接口。

只给 editor / auth_lib 页面用，跟配置、采集数据完全无关：

- `_id` 用 ES 自动生成（允许同名多条，不用名称做主键）；
- 字段先只有 3 个：`name` / `content` / `is_valid`（外加 `created_at` / `updated_at`）；
- `content` 就是一串使用者自定义的字符（登录体 / Cookie / Token / 任意串），平台不解析、
  不校验格式，怎么用完全由使用者自己在代码里决定；
- `is_valid` 是 bool，默认 True；
- 导入导出都是 JSON（数组，元素同上面 3 个字段）；导入只新增、不覆盖存量。
"""
from __future__ import annotations

import json
from datetime import datetime

from fastapi import APIRouter, HTTPException, Query, Request, Response
from pydantic import BaseModel, Field

import paging
from store import store

auth_router = APIRouter(prefix='/api/auth-lib', tags=['auth-lib'])

MAX_IMPORT_BYTES = 8 * 1024 * 1024


class AuthIn(BaseModel):
    name: str = Field(..., description='请求授权名称（必填）')
    content: str = Field('', description='授权内容（使用者自定义的字符串）')
    is_valid: bool = Field(True, description='是否有效（默认 True）')


def _as_bool(value, default: bool = True) -> bool:
    """宽松转 bool：JSON 布尔 / 0/1 / 'true'/'false' 都认，空值走默认。"""
    if value is None or value == '':
        return default
    if isinstance(value, str):
        return value.strip().lower() not in ('0', 'false', 'no', 'off', 'n')
    return bool(value)


def _clean(data: dict) -> dict:
    """统一清洗：名称去空白非空、content 转字符串、is_valid 转 bool。"""
    name = str(data.get('name') or '').strip()
    if not name:
        raise HTTPException(400, '名称不能为空')
    return {
        'name': name,
        'content': str(data.get('content') or ''),
        'is_valid': _as_bool(data.get('is_valid'), True),
    }


@auth_router.get('', summary='请求授权列表（不返回 content）')
async def list_auths(keyword: str = '',
                     limit: int = Query(paging.LIMIT_DEFAULT, ge=1, le=paging.LIMIT_MAX),
                     offset: int = Query(0, ge=0)) -> dict:
    paging.window(limit, offset, '请求授权')
    return store.list_auths(keyword, limit, offset)


@auth_router.get('/export', summary='导出全部请求授权（JSON 文件下载）')
async def export_auths() -> Response:
    rows = store.export_auths()
    body = json.dumps(rows, ensure_ascii=False, indent=2)
    stamp = datetime.now().strftime('%Y%m%d_%H%M')
    return Response(
        body.encode('utf-8'),
        media_type='application/json; charset=utf-8',
        headers={
            'Content-Disposition': f'attachment; filename="spiderforge_auth_{stamp}.json"',
            'Cache-Control': 'no-store',
        })


@auth_router.post('/import', summary='导入请求授权（JSON 数组，逐条新增）')
async def import_auths(request: Request) -> dict:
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
        raise HTTPException(400, 'JSON 顶层应是数组（每条一个授权），或 {"items": [...]}')

    valid: list[dict] = []
    failed: list[dict] = []
    for index, item in enumerate(data, start=1):
        if not isinstance(item, dict):
            failed.append({'index': index, 'name': '', 'why': '不是对象'})
            continue
        try:
            valid.append(_clean(item))
        except HTTPException as exc:
            failed.append({'index': index, 'name': str(item.get('name') or ''),
                           'why': exc.detail})
    imported = store.import_auths(valid) if valid else 0
    return {'ok': True, 'total': len(data), 'imported': imported, 'failed': failed}


@auth_router.post('', summary='新建请求授权（ES 自动生成 _id）')
async def create_auth(payload: AuthIn) -> dict:
    data = _clean(dict(payload))
    aid = store.create_auth(data)
    return {'ok': True, 'id': aid, 'item': store.get_auth(aid)}


@auth_router.get('/{auth_id}', summary='取一条请求授权（含 content）')
async def get_auth(auth_id: str) -> dict:
    row = store.get_auth(auth_id)
    if not row:
        raise HTTPException(404, '请求授权不存在')
    return row


@auth_router.put('/{auth_id}', summary='更新一条请求授权')
async def update_auth(auth_id: str, payload: AuthIn) -> dict:
    data = _clean(dict(payload))
    row = store.update_auth(auth_id, data)
    if not row:
        raise HTTPException(404, '请求授权不存在')
    return {'ok': True, 'item': row}


@auth_router.delete('/{auth_id}', summary='删除一条请求授权')
async def delete_auth(auth_id: str) -> dict:
    if not store.delete_auth(auth_id):
        raise HTTPException(404, '请求授权不存在')
    return {'ok': True}
