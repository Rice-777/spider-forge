# -*- coding: utf-8 -*-
# -------------------------------------------------
# File:          jobs.py
# IDE:           PyCharm
# Description:   任务注册表与并发配额
# Author:        Rice
# date:          2026/11/13
# -------------------------------------------------
"""任务注册表与并发配额。

- `slots`：并发上限信号量（`config.MAX_CONCURRENCY`），`/run` 抢、流结束释放。
- `JobHandle`：一次正在执行的采集，只记录 pid 和状态。
- `JOBS`：run_id → JobHandle，供 `/api/meta` 与运维排查用。

停止没有接口：断开 SSE 连接，服务端每 100ms 检查一次 `is_disconnected()`，
看到断连就杀掉整棵进程树。
"""
from __future__ import annotations

import subprocess
import threading

from config import MAX_CONCURRENCY

slots = threading.Semaphore(MAX_CONCURRENCY)
JOBS: dict[str, 'JobHandle'] = {}


class JobHandle:
    """一次执行：starting → running → finished。"""

    def __init__(self, job_id: str):
        self.job_id = job_id
        self.proc: subprocess.Popen | None = None
        self.state = 'starting'
