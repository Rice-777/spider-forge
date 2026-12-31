# -*- coding: utf-8 -*-
# -------------------------------------------------
# File:          config.py
# IDE:           PyCharm
# Description:   统一配置：路径、端口、ES 连接、执行器限制、子进程环境
# Author:        Rice
# date:          2026/11/13
# -------------------------------------------------
"""集中配置：所有环境变量都在这里读，其余模块只 import 常量。

依赖方向：`config` 不 import 任何本项目模块（只有标准库），
所以它可以被服务端、子进程、验证脚本无条件 import。
"""
from __future__ import annotations

import ipaddress
import os
import sys
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
STATIC_DIR = BASE_DIR / 'static'

# 子进程入口与「虚拟工作文件名」（只用于 traceback 里的文件名，不创建、不写入）
RUNNER = BASE_DIR / 'runner_child.py'
JOBS_DIR = BASE_DIR / 'jobs'

# ---------------------------------------------------------------- 服务
HOST = os.environ.get('SF_HOST', '0.0.0.0')
PORT = int(os.environ.get('SF_PORT', '5555'))

# 执行器
MAX_CONCURRENCY = int(os.environ.get('SF_MAX_CONCURRENCY', '3'))  # 同时跑几个采集
DEFAULT_TIMEOUT = float(os.environ.get('SF_DEFAULT_TIMEOUT', '300'))
MAX_TIMEOUT = float(os.environ.get('SF_MAX_TIMEOUT', '1800'))
IS_WIN = os.name == 'nt'

# 前端「ES 状态提示条」要不要**定时轮询** /api/health。
# 默认按平台走：
#   Windows（本机调试）→ 开：ES 没起时提示条能自己恢复，不用手点重试
#   Linux（容器/服务器）→ 关：省掉每 5 秒一条请求，日志干净，靠接口 503 触发更省事
# 想强制指定就设 SF_HEALTH_POLL=1 / 0。
_health_poll_env = os.environ.get('SF_HEALTH_POLL', '').strip().lower()
HEALTH_POLL = IS_WIN if not _health_poll_env else _health_poll_env in ('1', 'true', 'yes', 'on')

POLL = 0.1          # 队列轮询间隔：越小半行越实时
PING_EVERY = 10.0   # SSE 空闲保活间隔（秒）

# ---------------------------------------------------------------- 鉴权
# 登录密钥。改这里，或者设环境变量 SF_AUTH_KEY 覆盖 —— 推荐后者：
# 不要把真实密钥写死在代码里，用环境变量 SF_AUTH_KEY 注入。
AUTH_KEY = os.environ.get('SF_AUTH_KEY', 'sf-change-me-2026')
# 无操作多久失效（滑动续期）：每次带 cookie 的请求都会把它往后推
AUTH_IDLE_TTL = int(os.environ.get('SF_AUTH_IDLE_TTL', str(8 * 3600)))
# 从登录那一刻算的硬上限：续期不能突破它，避免「一直在用 = 永不失效」
AUTH_MAX_TTL = int(os.environ.get('SF_AUTH_MAX_TTL', str(7 * 24 * 3600)))
AUTH_COOKIE = 'sf_session'
AUTH_SESSION_FILE = JOBS_DIR / 'auth_sessions.json'   # 落盘，服务重启不掉线
# 登录限速：连错几次开始锁，锁定时长按 2 倍退避，封顶 5 分钟
AUTH_FAIL_LIMIT = int(os.environ.get('SF_AUTH_FAIL_LIMIT', '5'))
AUTH_LOCK_SECONDS = int(os.environ.get('SF_AUTH_LOCK_SECONDS', '60'))
# 锁定时长的上限：退避公式是 min(AUTH_LOCK_SECONDS * 2^n, 这个值)
#   默认：60 → 120 → 240 → 300 → 300 …
# 注意：起始值不要设到 ≥ 上限，否则乘法永远被上限吃掉，退避形同不存在（变成恒定锁定）。
AUTH_LOCK_MAX = int(os.environ.get('SF_AUTH_LOCK_MAX', '300'))
# 脚本用的免登录通道：请求头带上密钥即可，不发 cookie、不占会话表
AUTH_HEADER = 'X-Auth-Key'
# cookie 要不要加 Secure 标记。默认关 —— 本地 http 调试时加了浏览器直接不收 cookie。
# 部署在 HTTPS 后面（Cloudflare Tunnel / nginx + 证书）时设 SF_COOKIE_SECURE=1。
COOKIE_SECURE = os.environ.get('SF_COOKIE_SECURE', '0').strip().lower() in ('1', 'true', 'yes', 'on')
# 是否信任反代/tunnel 传来的真实访客 IP。默认关 —— 开了但前面没有可信代理，
# 任何人都能伪造 CF-Connecting-IP 绕过登录限速。
TRUST_PROXY = os.environ.get('SF_TRUST_PROXY', '0').strip().lower() in ('1', 'true', 'yes', 'on')
# 只有**来自这些网段**的请求才允许用转发头里的 IP。默认只信本机（cloudflared 跑在宿主上）。
# 如果 cloudflared 是另一个容器，要把 docker 网段加进来，例如：
#   SF_TRUST_PROXY_FROM=127.0.0.1/32,::1/128,172.16.0.0/12
TRUST_PROXY_NETS = tuple(
    ipaddress.ip_network(item.strip(), strict=False)
    for item in os.environ.get(
        'SF_TRUST_PROXY_FROM', '127.0.0.1/32,::1/128').split(',')
    if item.strip()
)
TRUST_PROXY_HEADERS = ('cf-connecting-ip', 'x-real-ip', 'x-forwarded-for')

# ---------------------------------------------------------------- Elasticsearch
ES_URL = os.environ.get("PLATFORM_ES_URL", "http://127.0.0.1:9200")
ES_KEY = os.environ.get('PLATFORM_ES_KEY', '')
ES_TIMEOUT = 57     # 单次请求超时（秒）：ES 默认 30s 容易在批量写时掐断
ES_MAX_RETRIES = 3

# ---------------------------------------------------------------- 采集内核
# 引擎 → 展示名（`/api/config` 与生成脚本的文档头都用这份）
ENGINE_LABELS = {'requests': 'requests', 'curl_cffi': 'curl_cffi', 'httpx': 'httpx',
                 'pwr_render': 'pwr_render'}

# 「加载页面」预览：并发限死（同时起太多子进程没意义），正文过大直接截断
PREVIEW_SLOTS = int(os.environ.get('SF_PREVIEW_SLOTS', '2'))
MAX_PREVIEW_BYTES = 6 * 1024 * 1024


# ---------------------------------------------------------------- 入库默认值
# 约定字段取不到时填什么。集中在 config.py：`validators` 只管"怎么校验"，
# 想换占位文案/兜底时间改这里，不用动校验逻辑。
#
# 按归属分工（2026-12-15）：列表只管 `title` / `url` / `date`；详情只管 `content`。
# 详情里的 title / date / url 不补默认也不校验格式；只有对应归属字段缺失/不合格
# 才会按这里的值补。
DEFAULT_TITLE = 'spiderforge: None Title'
# 兜底时间：1970-01-01 08:00:00（本机时区）= epoch 0，和下面的 ts 对得上；
# 前端/runner 看到 date_ts <= DEFAULT_DATE_TS 就当"没有日期"（显示 -、排序垫底）。
DEFAULT_DATE = '1970-01-01 08:00:00'
DEFAULT_DATE_TS = 0
DEFAULT_CONTENT = 'spiderforge None Content'


# ---------------------------------------------------------------- 注入锚点
# 生成器把这两行**原样**写进脚本（是字符串字面量、不是注释 —— `strip_comments()`
# 会删注释和模块 docstring，但不会删表达式语句），compose 的 line hook 用
# `contains` 精确匹配它们。
#
# **只在这里定义一次**：以前生成器和 compose_ops 各写一份，改模板忘改另一边时
# 注入会静默不命中（CstComposer 只 warn），代码照跑、只是不入库。
MARK_IMPORT = '*******import*******'
MARK_SAVE = '*******save*******'


def worker_python() -> str:
    """执行子进程用的解释器。

    优先环境变量 `WORKER_PYTHON`，其次项目内的 `.venv`、项目同级的 `.venv`
    （`spiderforge/../.venv`，跟着项目一起搬），最后退回当前解释器
    —— 服务本身就是用 venv 起的，通常已经够用。
    """
    raw = os.environ.get('WORKER_PYTHON')
    if raw and Path(raw).exists():
        return raw
    for root in (BASE_DIR, BASE_DIR.parent):
        for candidate in (root / '.venv' / 'Scripts' / 'python.exe',
                          root / '.venv' / 'bin' / 'python'):
            if candidate.exists():
                return str(candidate)
    return sys.executable


def child_env() -> dict:
    """子进程环境：强制 UTF-8 + 不缓冲，否则日志会被子进程自己攒住。

    顺带把本地回环地址塞进 NO_PROXY —— 生成的脚本常打内置示例站，
    机器上挂着系统代理时会被拦成 502（踩过）。
    """
    env = os.environ.copy()
    env['PYTHONIOENCODING'] = 'utf-8'
    env['PYTHONUTF8'] = '1'
    env['PYTHONUNBUFFERED'] = '1'
    env['PYTHONPATH'] = str(BASE_DIR) + (
        os.pathsep + env['PYTHONPATH'] if env.get('PYTHONPATH') else '')

    no_proxy = env.get('NO_PROXY') or env.get('no_proxy') or ''
    hosts = [h.strip() for h in no_proxy.split(',') if h.strip()]
    for host in ('127.0.0.1', 'localhost'):
        if host not in hosts:
            hosts.append(host)
    env['NO_PROXY'] = ','.join(hosts)
    env['no_proxy'] = env['NO_PROXY']
    return env
