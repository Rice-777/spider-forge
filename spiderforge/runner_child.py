# -*- coding: utf-8 -*-
# -------------------------------------------------
# File:          runner_child.py
# IDE:           PyCharm
# Description:   子进程入口：stdin 读代码 → 灌 linecache → exec
# Author:        Rice
# date:          2026/11/13
# -------------------------------------------------
"""子进程执行入口: 代码由 stdin 传入(不落盘), 执行后通过 stdout 回传结构化事件。

spec(JSON, 从 stdin 读):
    {"code": "...", "work_file": "...forge.py"}

事件协议(逐行, 其余行视为普通日志):
    @@EVENT@@{"_type": "item|error", ...}

代码不落盘, 但 traceback 仍能显示源码行: 执行前把源码灌进 linecache,
用 work_file 作为虚拟文件名(磁盘上不存在, 只作标签)。
"""
import json
import linecache
import sys
import traceback

EVENT_PREFIX = '@@EVENT@@'


def emit(_type, **kwargs):
    payload = {'_type': _type}
    payload.update(kwargs)
    sys.stdout.write(EVENT_PREFIX + json.dumps(payload, ensure_ascii=False) + '\n')
    sys.stdout.flush()


def register_source(filename, code):
    """把源码登记到 linecache(虚拟文件, 不落盘), 供 traceback 显示源码行。"""
    linecache.cache[filename] = (len(code), None, code.splitlines(True), filename)


def run_code(code, work_file):
    """只做一件事：执行传进来的这段代码（临时代码已包含一切附加逻辑）。"""
    register_source(work_file, code)
    namespace = {'__name__': '__main__'}
    exec(compile(code, work_file, 'exec'), namespace)
    return 0


def _flush_index():
    """写过库的脚本跑完后刷一次索引，保证"看到 done 时数据已经查得到"。

    能力由 `platform_api.flush_index()` 提供；没 import 它（纯打印脚本、
    采集预览脚本）就跳过 —— 不能用 `import` 探测，那会把模块硬拉起来。
    """
    module = sys.modules.get('platform_api')
    flush = getattr(module, 'flush_index', None)
    if flush is None:
        return
    try:
        flush()
    except Exception:      # noqa: BLE001  刷不动不影响已写入的数据
        pass


def main():
    spec = json.loads(sys.stdin.read() or '{}')
    code = spec.get('code') or ''
    work_file = spec.get('work_file') or 'forge.py'

    if not code.strip():
        emit('error', message='没有可执行代码')
        return 2
    try:
        rc = run_code(code, work_file)
    except SystemExit as exc:
        # 脚本自己主动退出（比如"没解析出记录"）：`exit(1)` 报错、`exit(0)` 算正常结束，
        # 别一律当异常——否则 `SystemExit: 1` 这种消息对排查毫无用处。
        code_num = exc.code if isinstance(exc.code, int) else 1
        text = exc.code if isinstance(exc.code, str) else ''
        if code_num:
            emit('error', message=text or f'脚本主动退出（退出码 {code_num}）')
        rc = code_num
    except BaseException as exc:
        emit('error', message='%s: %s' % (type(exc).__name__, exc),
             traceback=traceback.format_exc()[-4000:])
        return 1
    finally:
        # 必须在 emit('done') 之前：前端看到 done 就会去查库，此时数据得已经能搜到
        _flush_index()
    if rc == 0:
        emit('done')
    return rc


if __name__ == '__main__':
    sys.exit(main())
