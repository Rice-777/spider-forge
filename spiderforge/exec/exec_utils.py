# -*- coding: utf-8 -*-
# -------------------------------------------------
# File:          exec_utils.py
# IDE:           PyCharm
# Description:   起子进程、读日志、产出事件流、SSE 格式化、一次性执行
# Author:        Rice
# date:          2026/11/13
# -------------------------------------------------
"""子进程执行 + 事件流。

实现要点（都是踩过的坑，别改回去）：

1. `bufsize=0`：默认缓冲下 `read(4096)` 会等满才返回，输出会攒到进程结束一起吐。
2. stdout / stderr 各一个读线程 → 一个队列：单线程读会被写满的 stderr 卡死。
3. 0.1s 轮询 + 把 pending 当 `partial` 行发出：`print(x, end="")` 也能实时看到。
4. 生成器必须是 **async**：同步生成器被 Starlette 丢进线程池，客户端断连时不会被关闭，
   `finally` 不执行 → 子进程变孤儿。`finally` 里**不能 await**（取消态会立刻抛
   CancelledError，把清理和并发槽释放全跳过）。
5. 代码不落盘：spec（含代码）走 stdin，traceback 靠 `runner_child.py` 里的 linecache。

事件名沿用前端约定（`static/editor.js` 认这几个）：
`start / log / item / done / error / ping`，外加子进程用 `@@EVENT@@` 前缀回传的
结构化 item / error。
"""
from __future__ import annotations

import asyncio
import json
import queue
import subprocess
import threading
import time
from typing import AsyncIterator

from fastapi import Request

from config import BASE_DIR, PING_EVERY, POLL, RUNNER, child_env, worker_python
from cs_logger import LoggerHandler
from jobs import JOBS, JobHandle, slots
from proc import (EVENT_PREFIX, feed_stdin, job_env, kill_tree, reader,
                  spawn_runner)
from store.store_utils import now

logger = LoggerHandler()


# ---------------------------------------------------------------- 进程工具
# kill_tree / reader / feed_stdin / job_env 都在根目录 `proc.py`：
# 那部分是纯进程逻辑（不依赖 Web），`forge_kit.py` 单独调用时共用同一套，
# 免得出现「平台上能停、脚本里停不掉」的漂移。


# ---------------------------------------------------------------- 事件流

async def event_stream(request: Request, job: JobHandle, spec_json: bytes,
                       timeout: float, meta: dict) -> AsyncIterator[tuple[str, dict]]:
    """跑子进程并逐行产出 (事件名, 数据)；并发槽由调用方抢、这里释放。"""
    started = time.perf_counter()
    run_id = job.job_id
    proc: subprocess.Popen | None = None
    status, error, exit_code = 'done', '', None
    items: list[dict] = []

    def elapsed() -> float:
        return round(time.perf_counter() - started, 3)

    try:
        yield ('start', {'run_id': run_id, 'timeout': timeout,
                         'started_at': now(), **meta})

        proc = spawn_runner(spec_json, job_env(meta.get('code_id'), meta.get('data_id')))
        job.proc = proc
        job.state = 'running'
        threading.Thread(target=feed_stdin, args=(proc, spec_json), daemon=True).start()

        q: 'queue.Queue' = queue.Queue()
        for stream, name in ((proc.stdout, 'stdout'), (proc.stderr, 'stderr')):
            threading.Thread(target=reader, args=(stream, name, q), daemon=True).start()

        open_streams = {'stdout': True, 'stderr': True}
        pending = {'stdout': '', 'stderr': ''}
        partial_sent = {'stdout': False, 'stderr': False}
        got_output = False        # 子进程有没有吐过任何东西（用来区分「跑太久」和「没起来」）
        client_gone = False
        last_ping = time.monotonic()

        while open_streams['stdout'] or open_streams['stderr']:
            # 客户端断开（点停止 / 关页面 / 网络断）→ 立刻收工，finally 里杀进程树
            if await request.is_disconnected():
                client_gone = True
                break

            if time.perf_counter() - started > timeout:
                status = 'timeout'
                # 一点输出都没有 → 十有八九是子进程压根没跑起来（机器正忙、依赖导入被
                # Defender 扫得很慢，或者 stdin 没喂进去），跟「跑太久」是两回事
                if not got_output:
                    error = (f'运行超时({timeout}s)，子进程一点输出都没有'
                             f'（可能机器正忙 / 依赖导入被拖慢，稍后重试；'
                             f'也可能是启动即卡住）')
                else:
                    error = f'运行超时({timeout}s), 已终止'
                kill_tree(proc)
                yield ('error', {'message': error})
                break

            try:
                name, chunk = await asyncio.to_thread(q.get, True, POLL)
            except queue.Empty:
                # 半行（print 未换行）也及时吐出去
                for stream_name, buf in pending.items():
                    if buf:
                        yield ('log', {'line': buf, 'partial': True, 't': elapsed()})
                        pending[stream_name] = ''
                        partial_sent[stream_name] = True
                if time.monotonic() - last_ping >= PING_EVERY:
                    last_ping = time.monotonic()
                    yield ('ping', {'t': elapsed()})
                continue

            if chunk is None:                 # 该流 EOF
                open_streams[name] = False
                tail = pending.get(name, '')
                if tail:                      # 最后一行没换行符，按完整行收尾
                    yield ('log', {'line': tail.rstrip("\r"),
                                   'partial': partial_sent[name], 't': elapsed()})
                pending[name] = ''
                partial_sent[name] = False
                continue

            text = pending.get(name, '') + chunk
            got_output = True
            pieces = text.split("\n")
            pending[name] = pieces.pop()      # 尾部可能是不完整的行
            for piece in pieces:
                line = piece.rstrip("\r")
                was_partial = partial_sent[name]
                partial_sent[name] = False
                if was_partial and line == '':     # 只是换行符，内容已作为半行发过
                    continue
                if line.startswith(EVENT_PREFIX):
                    try:
                        event = json.loads(line[len(EVENT_PREFIX):])
                    except Exception:
                        yield ('log', {'line': line, 't': elapsed()})
                        continue
                    kind = event.get('_type')
                    if kind == 'item':
                        item = {'index': len(items), 'title': event.get('title', ''),
                                'url': event.get('url', '')}
                        items.append(item)
                        yield ('item', item)
                    elif kind == 'error':
                        status = 'error'
                        error = event.get('message', '') or '执行异常'
                        payload = {'message': error}
                        if event.get('traceback'):
                            payload['traceback'] = event['traceback']
                        yield ('error', payload)
                    continue
                yield ('log', {'line': line, 'partial': was_partial, 't': elapsed()})

        if client_gone:
            status, error = 'stopped', '客户端已断开, 进程已停止'
        else:
            try:
                exit_code = await asyncio.to_thread(proc.wait, 5)
            except subprocess.TimeoutExpired:
                kill_tree(proc)
                try:
                    exit_code = await asyncio.to_thread(proc.wait, 5)
                except Exception:
                    exit_code = None
            if status == 'done' and exit_code not in (0, None):
                status = 'error'
                error = error or f'采集代码异常退出, 退出码 {exit_code}'

        logger.info(msg=(f'run {run_id} 结束 | status={status} | '
                         f'items={len(items)} | {elapsed():.2f}s'))
        yield ('done', {'run_id': run_id, 'status': status, 'error': error,
                        'exit_code': exit_code, 'duration': elapsed(),
                        'item_count': len(items)})
    except Exception as exc:   # noqa: BLE001 —— 兜底：别让流半路抛给客户端
        logger.error(msg=f'run {run_id} 异常: {type(exc).__name__}: {exc}')
        yield ('error', {'message': f'{type(exc).__name__}: {exc}'})
    finally:
        # 取消/断连路径下 await 会立刻抛 CancelledError，清理必须同步完成
        job.state = 'finished'
        job.proc = None
        JOBS.pop(run_id, None)
        try:
            if proc is not None:
                kill_tree(proc)
                try:
                    proc.wait(timeout=5)
                except Exception:
                    pass
        finally:
            slots.release()


# ---------------------------------------------------------------- 输出格式

def sse_format(events: AsyncIterator[tuple[str, dict]]):
    """SSE：`event: X\\ndata: {...}\\n\\n`。"""
    async def _gen():
        async for name, data in events:
            if name == 'ping':
                yield ": ping\n\n"        # 注释帧，保活但不触发客户端事件
                continue
            yield f"event: {name}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"
    return _gen()


# ---------------------------------------------------------------- 一次性执行

def run_once(code: str, timeout: float = 90.0) -> dict:
    """同步跑一段代码，拿全部输出（「加载页面」预览用，不需要流式）。"""
    env = child_env()
    env.pop('PLATFORM_CODE_ID', None)
    try:
        proc = subprocess.run(
            [worker_python(), '-u', str(RUNNER)],
            input=json.dumps({'code': code, 'work_file': 'preview.forge.py'},
                             ensure_ascii=False).encode('utf-8'),
            capture_output=True, timeout=timeout, cwd=str(BASE_DIR), env=env)
        return {'stdout': proc.stdout.decode('utf-8', 'replace'),
                'stderr': proc.stderr.decode('utf-8', 'replace'),
                'returncode': proc.returncode, 'timed_out': False}
    except subprocess.TimeoutExpired:
        return {'stdout': '', 'stderr': '预览超时', 'returncode': None, 'timed_out': True}


def last_json(text: str) -> dict | None:
    """取 stdout 里最后一行可解析的 JSON（跳过 @@EVENT@@ 事件行）。"""
    for line in reversed(text.splitlines()):
        line = line.strip()
        if not line or line.startswith(EVENT_PREFIX):
            continue
        if line.startswith('{') and line.endswith('}'):
            try:
                return json.loads(line)
            except Exception:
                continue
    return None
