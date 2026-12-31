# -*- coding: utf-8 -*-
# -------------------------------------------------
# File:          cs_logger.py
# IDE:           PyCharm
# Description:   统一日志格式（只输出到 stdout/stderr，便于 docker logs 收集）
# Author:        Rice
# date:          2026/11/13
# -------------------------------------------------
"""日志：故意只挂 StreamHandler，不写文件。

- 容器里 `docker logs` / k8s 采集的就是 stdout/stderr；
- 服务本身不产生日志文件，重启/换容器不会留下垃圾；
- 采集子进程的 print 走的是另一条路（SSE），不经过这里。
"""
import logging

FMT = '%(asctime)s-%(filename)s-[line:%(lineno)d]-%(levelname)s: %(message)s'
DATEFMT = '%Y-%m-%d %H:%M:%S'


class LoggerHandler(logging.Logger):
    """一个带固定格式的 logger。"""

    def __init__(self, name: str = 'spiderforge', level: str = 'INFO'):
        super().__init__(name)
        self.setLevel(level)
        stream_handler = logging.StreamHandler()
        stream_handler.setLevel(level)
        stream_handler.setFormatter(logging.Formatter(FMT, datefmt=DATEFMT))
        self.addHandler(stream_handler)


def setup_root_logger(level: str = 'INFO') -> None:
    """让 `logging.getLogger(__name__)` 的记录也走同一套格式。

    LoggerHandler 是独立 logger，默认收不到 root 的记录；这里给 root 也挂一个同样
    格式的 StreamHandler，并先摘掉原有 handler，避免同一条日志打两遍。

    顺带把几个"每发一个请求就 INFO 一行"的库压到 WARNING，否则 ES 客户端的
    `HEAD /sf_codes 200` 会把我们自己的日志淹没。
    """
    root = logging.getLogger()
    for handler in list(root.handlers):
        root.removeHandler(handler)
    stream_handler = logging.StreamHandler()
    stream_handler.setFormatter(logging.Formatter(FMT, datefmt=DATEFMT))
    root.addHandler(stream_handler)
    root.setLevel(level)

    for name in ('elasticsearch', 'urllib3', 'httpx', 'httpcore'):
        logging.getLogger(name).setLevel(logging.WARNING)
    # ES 挂掉时 elastic_transport 每次请求都会打一屏「node has failed / retrying」+ traceback，
    # 而现在健康检查每几秒探一次，会刷爆日志。真错误（ERROR）仍然照常打。
    logging.getLogger('elastic_transport').setLevel(logging.ERROR)
