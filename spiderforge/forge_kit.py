# -*- coding: utf-8 -*-
# -------------------------------------------------
# File:          forge_kit.py
# IDE:           PyCharm
# Description:   脱离 Web 单独调用：生成 → 注入 → 执行
# Author:        Rice
# date:          2026/11/30
# -------------------------------------------------
"""把「生成 + 注入 + 执行」三步做成可直接 import 的接口，不经过 FastAPI。

Web 层（`forge_api` / `exec_api`）和这里的区别只是"怎么把结果送出去"：
那边是 HTTP + SSE，这里直接返回 dict / 迭代器。三件套的实现是同一份：

    generate()  →  forge.forge_utils.generate()（纯函数）
    compose()   →  exec.exec_compose_cst.compose()（纯函数）
    iter_events() / run()  →  proc.py（和 /run 同一套起进程逻辑）

用法：

    import forge_kit as kit

    # 1) 配置 → 代码
    built = kit.generate({"url": "https://example.com/list",
                          "parse": {"mode": "lxml", "item_xpath": "//li",
                                    "fields": [{"name": "title", "expr": "./a/text()"}]}})
    code = built["code"]

    # 2) 注入「入库」（op 用标签或下标都行）
    code = kit.compose(code, op="入库")["code"]

    # 3) 跑起来（code_id 决定入到哪个配置名下；不给就只打印不入库）
    result = kit.run(code, code_id="", timeout=120)
    print(result["status"], result["item_count"])
    for line in result["logs"]:
        print(line)

想边跑边处理日志：

    for event, data in kit.iter_events(code, code_id="", timeout=120):
        if event == "log":
            print(data["line"])

依赖边界：本模块 **不 import fastapi / starlette / pydantic**，
只需要 elasticsearch 客户端 + libcst + 采集引擎（和生成的脚本一样）。
"""
from __future__ import annotations

import json
import queue
import threading
import time
import uuid
from typing import Any, Iterator

import compose_ops
import proc
from config import DEFAULT_TIMEOUT, JOBS_DIR, MAX_TIMEOUT
from exec.exec_compose_cst import compose as _compose
from forge.forge_utils import generate as _generate

__all__ = ['generate', 'list_ops', 'op_config', 'compose', 'iter_events', 'run']


# ---------------------------------------------------------------- 生成
def generate(config: dict[str, Any], kind: str = 'list',
             full: bool = False, comments: bool = False) -> dict[str, Any]:
    """配置 → 脚本。返回 `{code, warnings, filename}`（与 /api/generate 一致）。

    `full=False`（默认）时 CONFIG 只写偏离默认的键，脚本更短；
    `full=True` 把默认值也写出来，便于拷走后手改。
    `comments=False`（默认）时生成的代码里不带 `#` 注释。
    """
    return _generate(config, kind=kind, full=full, comments=comments)


# ---------------------------------------------------------------- 注入
def list_ops(kind: str = 'list') -> list[dict[str, Any]]:
    """可选的额外操作（与 /api/compose/ops 同一份数据）。"""
    return compose_ops.for_kind(kind)


def op_config(kind: str = 'list', which: str | int = 1) -> dict[str, Any]:
    """取某个 op 的 config：`which` 可以是标签（'入库'）或下标（1）。

    下标就是 `list_ops()` 里的顺序 —— 第一个是「无」，所以 1 = 「入库」。
    """
    ops = list_ops(kind)
    if isinstance(which, int):
        if not 0 <= which < len(ops):
            raise ValueError(f'下标 {which} 超出范围（0~{len(ops) - 1}）')
        return ops[which]['config']
    for op in ops:
        if op['label'] == which:
            return op['config']
    raise ValueError(f'没有叫 {which!r} 的操作；可选：{[o["label"] for o in ops]}')


def compose(code: str, op: str | int | None = None,
            config: dict[str, Any] | None = None,
            params: dict[str, Any] | None = None,
            kind: str = 'list') -> dict[str, Any]:
    """注入。`op` 和 `config` 二选一（op 是便捷写法，内部就是查 `op_config`）。

    config 必须是 CstComposer 的原样配置（`compose_ops.py` 里那份），
    平台不往里加任何自定义键 —— 所以这里传出去的 config 可以直接给 CstComposer。
    """
    if config is None:
        if op is None:
            raise ValueError('要么给 op，要么给 config')
        config = op_config(kind, op)
    return _compose(code, config, params)


# ---------------------------------------------------------------- 执行
def _spec(code: str, run_id: str) -> bytes:
    """子进程 spec：代码走 stdin，`work_file` 只是 traceback 里的虚拟文件名。"""
    return json.dumps({
        'code': code,
        'work_file': str(JOBS_DIR / f'{run_id}.forge.py'),
    }, ensure_ascii=False).encode('utf-8')


def iter_events(code: str, *, code_id: str | None = None,
                data_id: str | None = None,
                timeout: float | None = None) -> Iterator[tuple[str, dict]]:
    """跑一段代码，逐条产出 `(事件, 数据)`。

    事件与 SSE 那套一致：`start` / `log` / `item` / `error` / `done`。
    区别是这里只吐**完整行**（SSE 会把半行按 `partial` 发，那是为了前端实时性）。
    """
    limit = float(timeout or DEFAULT_TIMEOUT)
    limit = max(1.0, min(limit, MAX_TIMEOUT))
    run_id = uuid.uuid4().hex[:10]
    started = time.perf_counter()

    def elapsed() -> float:
        return round(time.perf_counter() - started, 3)

    env = proc.job_env(code_id, data_id)
    yield ('start', {'run_id': run_id, 'timeout': limit, 'code_id': code_id})

    spec = _spec(code, run_id)
    child = proc.spawn_runner(spec, env, merge_stderr=True)
    q: 'queue.Queue' = queue.Queue()
    threading.Thread(target=proc.feed_stdin, args=(child, spec), daemon=True).start()
    threading.Thread(target=proc.reader, args=(child.stdout, 'stdout', q),
                     daemon=True).start()

    status, error, tail = 'done', '', ''
    items: list[dict] = []
    try:
        while True:
            if time.perf_counter() - started > limit:
                status, error = 'timeout', f'运行超时({limit:g}s)，已终止'
                proc.kill_tree(child)
                yield ('error', {'message': error})
                break
            try:
                _, chunk = q.get(timeout=0.1)
            except queue.Empty:
                continue
            if chunk is None:                       # EOF
                if tail.strip():
                    yield ('log', {'line': tail.rstrip("\r"), 't': elapsed()})
                break
            text = tail + chunk
            lines = text.split("\n")
            tail = lines.pop()
            for line in lines:
                for event in _emit_line(line, items, elapsed):
                    if event[0] == 'error':
                        status, error = 'error', event[1].get('message', '')
                    yield event
        try:
            exit_code = child.wait(timeout=5)
        except Exception:  # noqa: BLE001  孙进程还攥着管道，等不到就先杀
            proc.kill_tree(child)
            exit_code = child.returncode
        if status == 'done' and exit_code not in (0, None):
            status = 'error'
            error = error or f'执行异常退出，退出码 {exit_code}'
    finally:
        proc.kill_tree(child)
        try:
            child.wait(timeout=5)
        except Exception:  # noqa: BLE001
            pass

    yield ('done', {'run_id': run_id, 'status': status, 'error': error,
                    'duration': elapsed(), 'item_count': len(items),
                    'exit_code': child.returncode})


def _emit_line(line: str, items: list[dict], elapsed) -> list[tuple[str, dict]]:
    """一行原始输出 → 0~1 个事件（`@@EVENT@@` 结构化行，其余当日志）。"""
    line = line.rstrip("\r")
    if not line.startswith(proc.EVENT_PREFIX):
        return [('log', {'line': line, 't': elapsed()})] if line else []
    try:
        payload = json.loads(line[len(proc.EVENT_PREFIX):])
    except ValueError:
        return [('log', {'line': line, 't': elapsed()})]
    kind = payload.get('_type')
    if kind == 'item':
        item = {'index': len(items), 'title': payload.get('title', ''),
                'url': payload.get('url', '')}
        items.append(item)
        return [('item', item)]
    if kind == 'error':
        # runner_child 的兜底事件：异常在代码里就炸了
        return [('error', {'message': payload.get('message', '') or '执行异常',
                           'traceback': payload.get('traceback', '')})]
    return []


def run(code: str, *, code_id: str | None = None, data_id: str | None = None,
        timeout: float | None = None) -> dict[str, Any]:
    """跑一段代码并收齐结果。

    返回 `{status, error, exit_code, duration, item_count, items, logs, events}`：

    - `status`：`done` / `error` / `timeout`
    - `logs`：普通输出行（已去掉 `@@EVENT@@` 协议行）
    - `items`：采集条目（`save_rows` 每写成功一条会发一个）
    - `events`：原始事件序列，排障用
    """
    logs: list[str] = []
    items: list[dict] = []
    events: list[tuple[str, dict]] = []
    result: dict[str, Any] = {'status': 'error', 'error': '没有收到 done 事件',
                              'exit_code': None, 'duration': 0.0}
    for event, data in iter_events(code, code_id=code_id, data_id=data_id, timeout=timeout):
        events.append((event, data))
        if event == 'log':
            logs.append(data['line'])
        elif event == 'item':
            items.append(data)
        elif event == 'error':
            result['error'] = data.get('message', '')
        elif event == 'done':
            result.update({k: data.get(k) for k in
                           ('status', 'error', 'exit_code', 'duration')})
    result['item_count'] = len(items)
    result['items'] = items
    result['logs'] = logs
    result['events'] = events
    return result
