# -*- coding: utf-8 -*-
# -------------------------------------------------
# File:          forge_api.py
# IDE:           PyCharm
# Description:   生成接口：配置 → 代码；预览接口：真跑一次拿正文
# Author:        Rice
# date:          2026/11/13
# -------------------------------------------------
"""配置 → 代码，以及「加载页面」预览。

预览不是假请求：它生成一份「只采集不解析」的脚本，丢进子进程真跑一遍，
再把正文回给前端 —— 点选 XPath 时看到的 DOM 与实际采集用的是同一条链路。
"""
from __future__ import annotations

import asyncio
import json
import time

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse

from config import MAX_PREVIEW_BYTES, PREVIEW_SLOTS
from forge.forge_class import GenerateRequest, PreviewRequest
from forge.forge_utils import generate, resolve_url
from forge_core import DEFAULTS
from exec.exec_utils import last_json, run_once

forge_router = APIRouter(prefix='/api', tags=['forge'])

# 预览是「真跑一遍生成代码」，同时开太多子进程没意义，这里限个并发
_preview_slots = asyncio.Semaphore(PREVIEW_SLOTS)


@forge_router.post('/generate', summary='配置 JSON → {code, warnings, filename}（不落库）')
async def api_generate(payload: GenerateRequest, request: Request) -> JSONResponse:
    data = payload.model_dump()
    kind = data.pop('kind', 'list')
    full = bool(data.pop('full', False))         # 只控制 CONFIG 写多写少，不进 cfg
    comments = bool(data.pop('comments', False))  # 同上：只控制文本里有没有注释
    # 只把「用户显式给的值」传下去，其余交给 forge_core.DEFAULTS
    cfg = {key: value for key, value in data.items() if value is not None}
    cfg['base_url'] = str(request.base_url).rstrip('/')
    return JSONResponse(generate(cfg, kind=kind, full=full, comments=comments))


def _guess_content_type(text: str) -> str:
    """按正文猜 Content-Type（预览面板只用来显示类型）。"""
    head = text.lstrip()[:200]
    if head[:1] in ('{', '['):
        try:
            json.loads(text)
            return 'application/json; charset=utf-8'
        except json.JSONDecodeError:
            pass
    if head.startswith('<'):
        return 'text/html; charset=utf-8'
    return 'text/plain; charset=utf-8'


@forge_router.post('/preview', summary='加载页面：真跑一次采集，取回正文')
async def api_preview(payload: PreviewRequest, request: Request) -> JSONResponse:
    cfg = payload.model_dump()
    cfg['base_url'] = str(request.base_url).rstrip('/')
    cfg['parse'] = {'mode': 'none'}          # 预览只采集

    built = generate(cfg, emit='collect')
    resolved = resolve_url(cfg)

    timeout = float(DEFAULTS['timeout']) * (int(DEFAULTS['retries']) + 1) + 10
    started = time.monotonic()
    async with _preview_slots:
        result = await asyncio.to_thread(run_once, built['code'], min(timeout, 90))
    elapsed_ms = int((time.monotonic() - started) * 1000)

    if result['timed_out']:
        raise HTTPException(504, f'采集超时（{int(timeout)}s），生成的脚本已终止')
    envelope = last_json(result['stdout'])
    if result['returncode'] != 0 or envelope is None:
        last = (result['stderr'].strip().splitlines() or ['执行生成的代码失败'])[-1]
        raise HTTPException(502, f'执行生成的代码失败：{last}')
    if not envelope.get('ok'):
        raise HTTPException(502, f"采集失败：{envelope.get('error')}")

    content = str(envelope.get('content') or '')
    raw = content.encode('utf-8')
    if len(raw) > MAX_PREVIEW_BYTES:
        content = raw[:MAX_PREVIEW_BYTES].decode('utf-8', 'ignore')
        raw = content.encode('utf-8')

    return JSONResponse({
        'url': resolved,
        'status': 200,
        'content_type': _guess_content_type(content),
        'bytes': len(raw),
        'html': content,
        'elapsed_ms': elapsed_ms,
        'via': 'runner',        # 预览是跑生成代码拿到的，不是直接 requests
    })
