# -*- coding: utf-8 -*-
# -------------------------------------------------
# File:          proc.py
# IDE:           PyCharm
# Description:   子进程工具：起进程、读管道、杀进程树（不依赖 FastAPI）
# Author:        Rice
# date:          2026/11/30
# -------------------------------------------------
"""子进程的底层零件。

从 `exec/exec_utils.py` 抽出来的部分：**只管进程，不管 SSE**。
这样 `exec_utils`（Web 流式）和 `forge_kit`（单独调用）共用同一套起进程 / 杀进程逻辑，
不会出现"平台上能停、脚本里停不掉"这种漂移。

约定（都是踩过的坑，别改回去）：

1. `bufsize=0`：默认缓冲下 `read(4096)` 会等满才返回，输出会攒到进程结束才吐；
2. stdout / stderr 各一个读线程 → 一个队列（单线程读会被写满的另一路卡死）；
3. Windows 上用 `taskkill /T` 连孙进程一起杀 —— `kill()` 只杀直接子进程。
"""
from __future__ import annotations

import os
import queue
import signal
import subprocess

from config import BASE_DIR, IS_WIN, RUNNER, child_env, worker_python
from store.store_utils import ES_KEY, ES_URL

# 子进程往 stdout 回传结构化事件用的前缀（和 runner_child / platform_api 一致）
EVENT_PREFIX = '@@EVENT@@'


# ---------------------------------------------------------------- 进程
def kill_tree(proc: subprocess.Popen | None) -> None:
    """杀**整棵进程树**。

    - Windows：`taskkill /T` 连孙进程一起杀（`kill()` 只杀直接子进程）
    - Linux/macOS：子进程是用 `start_new_session=True` 起的，自成进程组，
      对它所在的组发信号能把子孙一起带走。**只 kill() 会留下孤儿**——
      采集脚本自己还会再起进程（curl_cffi 内部、用户代码里的 subprocess）。
    """
    if proc is None or proc.poll() is not None:
        return

    if IS_WIN:
        try:
            subprocess.run(['taskkill', '/F', '/T', '/PID', str(proc.pid)],
                           capture_output=True, timeout=15)
        except Exception:  # noqa: BLE001  杀不掉也要继续往下 kill 一次
            pass
    else:
        # 先把 pgid 记下来：proc 被回收后 os.getpgid(pid) 会抛 NoSuchProcess
        try:
            pgid = os.getpgid(proc.pid)
        except OSError:
            pgid = None
        if pgid is not None:
            try:
                os.killpg(pgid, signal.SIGTERM)     # 先礼
                try:
                    proc.wait(timeout=3)            # 等它自己退
                except subprocess.TimeoutExpired:
                    pass
                os.killpg(pgid, signal.SIGKILL)     # 后兵：组里可能还有残留
            except OSError:
                pass                                # 组已经空了

    try:
        proc.kill()
    except Exception:  # noqa: BLE001  已经退出
        pass


def spawn_runner(spec_json: bytes, env: dict, *, merge_stderr: bool = False) -> subprocess.Popen:
    """起一个 `runner_child.py`，spec 走 stdin（代码不落盘）。"""
    stderr = subprocess.STDOUT if merge_stderr else subprocess.PIPE
    # 两边都要让子进程「独立成组」，区别是 API 不同：
    #   Windows → CREATE_NEW_PROCESS_GROUP（taskkill /T 需要）
    #   Linux   → start_new_session=True（killpg 需要；不设就杀不到子孙）
    if IS_WIN:
        group_kw = {'creationflags': subprocess.CREATE_NEW_PROCESS_GROUP}
    else:
        group_kw = {'start_new_session': True}
    return subprocess.Popen(
        [worker_python(), '-u', str(RUNNER)],
        cwd=str(BASE_DIR),
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=stderr,
        bufsize=0,
        env=env,
        **group_kw)


def job_env(code_id=None, data_id=None) -> dict:
    """子进程环境：写库要用的 ES 连接 + 当前任务身份（`platform_api` 读这些）。

    身份走环境变量而不是参数，是因为 `platform_api` 在 import 时就读 `PLATFORM_CODE_ID`；
    一个子进程只跑一个任务，所以这样最省事、也最不会串号。
    列表任务需要 `PLATFORM_CODE_ID`；详情任务只需要 `PLATFORM_DATA_ID`，
    不传 code_id 时不写 `PLATFORM_CODE_ID`（避免从父进程环境继承到别的值）。
    """
    env = child_env()
    env['PLATFORM_ES_URL'] = ES_URL
    env['PLATFORM_ES_KEY'] = ES_KEY
    if code_id:
        env['PLATFORM_CODE_ID'] = str(code_id)
    else:
        env.pop('PLATFORM_CODE_ID', None)
    if data_id:
        env['PLATFORM_DATA_ID'] = str(data_id)
    else:
        env.pop('PLATFORM_DATA_ID', None)
    return env


# ---------------------------------------------------------------- 管道
def reader(stream, name: str, q: 'queue.Queue') -> None:
    """把某个流按块推进队列；EOF 时投递哨兵 None。"""
    try:
        while True:
            chunk = stream.read(4096)   # bufsize=0 → 返回"当前可用"字节
            if not chunk:
                break
            q.put((name, chunk.decode('utf-8', 'replace')))
    except Exception as exc:            # noqa: BLE001  管道被强杀
        q.put((name, f"\n[reader error] {exc}\n"))
    finally:
        q.put((name, None))
        try:
            stream.close()
        except Exception:               # noqa: BLE001
            pass


def feed_stdin(proc: subprocess.Popen, payload: bytes) -> None:
    """spec JSON 从 stdin 喂给子进程：无命令行长度限制，也不产生临时文件。"""
    try:
        if proc.stdin:
            proc.stdin.write(payload)
            proc.stdin.flush()
            proc.stdin.close()
    except Exception:                   # noqa: BLE001  子进程没读就退了
        pass
