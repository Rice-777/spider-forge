# -*- coding: utf-8 -*-
# -------------------------------------------------
# File:          exec_api.py
# IDE:           PyCharm
# Description:   执行接口：compose 注入、/run 流式执行、/run/test 快速测试
# Author:        Rice
# date:          2026/11/13
# -------------------------------------------------
"""执行侧三个接口。

`compose` 是纯函数（代码 + 选项 → 代码），不存储；`run` 才真正起子进程。
前端固定顺序：先 compose 注入「入库」，再把返回的临时代码交给 run —— 所以
`run` 拿到的永远是一份可直接执行的完整代码。
"""
from __future__ import annotations

import asyncio
import json
import uuid

import compose_ops
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import StreamingResponse

from config import DEFAULT_TIMEOUT, JOBS_DIR, MAX_CONCURRENCY, MAX_TIMEOUT
from cs_logger import LoggerHandler
from exec.exec_class import ComposeIn, RunIn, RunTestIn
from exec.exec_compose_cst import compose
from exec.exec_utils import event_stream, sse_format
from jobs import JOBS, JobHandle, slots
from store import store

exec_router = APIRouter(prefix='/api', tags=['exec'])
logger = LoggerHandler()


def _sse(events, **headers) -> StreamingResponse:
    return StreamingResponse(sse_format(events), media_type='text/event-stream; charset=utf-8', headers={
        'Cache-Control': 'no-cache, no-transform',
        'X-Accel-Buffering': 'no',
        'Connection': 'keep-alive',
        **headers,
    })


def _start(request: Request, code: str, timeout: int, meta: dict):
    """抢并发槽 → 建 job → 返回事件流。并发满了直接 429（不排队）。"""
    if not slots.acquire(blocking=False):
        raise HTTPException(429, f'并发已达上限 {MAX_CONCURRENCY}，请稍后再试')

    run_id = uuid.uuid4().hex[:10]
    job = JobHandle(run_id)
    JOBS[run_id] = job
    meta = {**meta, 'run_id': run_id}
    # 虚拟路径：只作 traceback 里的文件名，磁盘上没有这个文件
    spec = {'code': code, 'work_file': str(JOBS_DIR / f'{run_id}.forge.py')}
    spec_json = json.dumps(spec, ensure_ascii=False).encode('utf-8')

    logger.info(msg=(f"run {run_id} 开始 | code_id={meta.get('code_id')} | "
                     f"type={meta.get('type')} | timeout={timeout}s"))
    events = event_stream(request, job, spec_json, timeout, meta)
    return _sse(events, **{'X-Run-Id': run_id})


def _timeout(raw) -> float:
    value = float(raw or DEFAULT_TIMEOUT)
    return max(1.0, min(value, MAX_TIMEOUT))


@exec_router.get('/compose/ops', summary='可选的额外操作（拼装配置的唯一来源）')
async def list_compose_ops(kind: str = 'list') -> dict:
    """`ops` 里的 config 就是 CstComposer 的配置，前端拿到后原样带回 /compose。

    操作本身（注入什么代码、参数多少）写在根目录 `compose_ops.py`，
    改那里就生效，页面不用动。`kind` 只用来筛掉不适用于当前页面类型的操作。
    """
    return {'kind': kind, 'ops': compose_ops.for_kind(kind)}


@exec_router.post('/codes/{code_id}/compose', summary='注入入库代码（不执行、不存储）')
async def compose_code(code_id: str, payload: ComposeIn) -> dict:
    if not store.get_code(code_id):
        raise HTTPException(404, '代码不存在')
    try:
        # libcst 解析是毫秒级的 CPU 活，丢线程池，别卡事件循环
        return await asyncio.to_thread(compose, payload.code, payload.config, payload.params)
    except ValueError as exc:                # 配置不合法 / 代码有语法错 / 缺占位符参数
        raise HTTPException(400, str(exc)) from exc


@exec_router.post('/codes/{code_id}/run', summary='执行代码，日志流式返回（SSE）')
async def run_code(code_id: str, payload: RunIn, request: Request):
    row = store.get_code(code_id)
    if not row:
        raise HTTPException(404, '代码不存在')

    detail = payload.type == 'detail'
    code = payload.code
    if not code.strip():                      # 编辑框空着就用库里存的那份
        code = row.get('code_detail' if detail else 'code_list') or ''

    # 库里存了注入规则、并且调用方明确要求用它 → 服务端先注入再跑。
    # 没存 / 没要求就走老路（前端已经拼好的代码原样执行），两条路互斥，不会注入两次。
    injected = ''
    if payload.apply_store_compose:
        field = 'compose_detail' if detail else 'compose_list'
        stored = row.get(field) or {}
        cfg = stored if isinstance(stored, dict) else {}
        if cfg:
            if code.strip():
                try:
                    built = await asyncio.to_thread(compose, code, cfg, payload.params or {})
                except ValueError as exc:
                    raise HTTPException(400, f'按库里的注入规则注入失败：{exc}') from exc
                code = built['code']
                injected = 'store'
                logger.info(msg=f'run 用库里的注入规则 | code_id={str(code_id)[:8]} | '
                                f"新增 {built['stats']['added']} 行 · "
                                f"改写 {built['stats']['modified']} 行")

    if not code.strip():
        raise HTTPException(400, '该任务没有这份代码，请先在编辑页保存')

    # 运行拿到的已经是拼好的代码，这里没有 options —— 拼装参数在 compose 那一步用掉了
    meta = {'code_id': code_id, 'type': payload.type, 'data_id': payload.data_id,
            'injected': injected}
    return _start(request, code, _timeout(payload.timeout), meta)


@exec_router.post('/run/test', summary='快速测试：不依赖代码库直接跑一段代码')
async def run_test(payload: RunTestIn, request: Request):
    if not payload.code.strip():
        raise HTTPException(400, '没有可执行的代码')
    # code_id=0：这次运行不带入库身份（生成页的「运行测试」就是这个语义）
    meta = {'code_id': 0, 'type': 'list', 'data_id': None}
    return _start(request, payload.code, _timeout(payload.timeout), meta)
