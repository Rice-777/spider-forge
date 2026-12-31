# -*- coding: utf-8 -*-
# -------------------------------------------------
# File:          auth_gate.py
# IDE:           PyCharm
# Description:   前置鉴权：一个登录密钥 + 服务端会话表 + 登录限速
# Author:        Rice
# date:          2026/12/08
# -------------------------------------------------
"""前置鉴权。没登录就访问不到任何页面 / 接口。

三条设计决定（都不是随手选的）：

1. **默认全拦，白名单放行**。黑名单漏一个就是洞，白名单漏一个只是多登录一次。
2. **页面回 302，接口回 401 JSON**。接口也 302 的话，`fetch` 会跟到登录页拿到
   200 + 一段 HTML，`JSON.parse` 才炸 —— 报错信息完全指不出"你没登录"。
3. **会话存服务端 + HttpOnly Cookie**。token 不进 JS（XSS 偷不走），
   过期时间只在服务端算，客户端改不了。

会话落盘在 `jobs/auth_sessions.json`：不落盘的话服务一重启所有人掉线，
而这个项目开发期重启很频繁。也不用 ES —— ES 挂掉时得还能登录进来看错误提示，
把鉴权依赖 ES 是死锁。

**这个文件假设只有一个进程在写**（就是服务进程）。别在别的脚本里 import 本模块
并把 `_SESS` 写回同一个文件 —— 那份内存表会把服务进程刚发的会话覆盖掉。
要测过期逻辑，先把 `config.AUTH_SESSION_FILE` 指到临时路径。
"""
from __future__ import annotations

import hmac
import ipaddress
import json
import os
import secrets
import time
from typing import Any
from urllib.parse import quote

from fastapi import APIRouter, Request
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse

import config

router = APIRouter()

# 不用登录就能访问的路径。**新增公开路径想清楚再往这里加。**
OPEN_PATHS = (
    '/login',            # 登录页
    '/favicon.ico',      # 浏览器自动请求，拦了只会在控制台刷红字
    '/api/auth/login',   # 提交密钥
    '/api/auth/logout',  # 登出：没登录也必须能清掉过期 cookie
    '/api/auth/me',      # 登录页用它判断"是不是已经登录了"
    # 内置示例站：**必须公开**，否则「试配置」这条路直接断掉。
    # `/api/preview` 是服务端带外抓取的，它不会带用户的 cookie，
    # 一拦就抓到登录页（实测返回 7129 字节的登录 HTML）。
    # 内容是假数据（假新闻标题），公开没有信息泄露。
    '/demo',
)

# 前缀匹配的公开路径（带参数的页面）
OPEN_PREFIXES = (
    '/story/',           # /story/{id}：示例详情页，同上，预览 / 采集都要能抓
)

# ---------------------------------------------------------------- 会话表
# token -> {'created': 登录时刻, 'seen': 最后一次活动, 'ip' / 'ua': 谁在用}
# token 是唯一的凭据，ip / ua 只是记录（给排查和「这串是谁的」用），**不参与校验**。
_SESS: dict[str, dict[str, Any]] = {}
_LOADED = False
_LAST_SAVE = 0.0

# 记录里的字段长度上限：UA 能有几百字符，别让它把文件撑大
_UA_MAX = 120
_IP_MAX = 64


def _alive(rec: dict[str, Any], now: float) -> bool:
    return (now - rec.get('seen', 0) < config.AUTH_IDLE_TTL
            and now - rec.get('created', 0) < config.AUTH_MAX_TTL)


def _load() -> None:
    """首次用到时把会话从磁盘读回来（只读一次）。"""
    global _LOADED
    if _LOADED:
        return
    _LOADED = True
    try:
        raw = json.loads(config.AUTH_SESSION_FILE.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return
    if not isinstance(raw, dict):
        return
    now = time.time()
    for token, rec in raw.items():
        if isinstance(rec, dict) and _alive(rec, now):
            # 老记录没有 ip / ua：补空串，别因为升级把已登录的会话判死
            _SESS[token] = {'created': float(rec.get('created', now)),
                            'seen': float(rec.get('seen', now)),
                            'ip': str(rec.get('ip') or ''),
                            'ua': str(rec.get('ua') or '')}


def _save(force: bool = False) -> None:
    """落盘。每个请求都写太浪费，最多 60 秒写一次（`force` 跳过节流）。

    写失败**不能静默**：文件落后于内存时，已撤销的 token 会在下次重启被复活。
    """
    global _LAST_SAVE
    now = time.time()
    if not force and now - _LAST_SAVE < 60:
        return
    _LAST_SAVE = now
    tmp = config.AUTH_SESSION_FILE.with_suffix('.tmp')
    try:
        config.AUTH_SESSION_FILE.parent.mkdir(parents=True, exist_ok=True)
        tmp.write_text(json.dumps(_SESS, ensure_ascii=False), encoding='utf-8')
        # 重试 3 次：`os.replace` 在 Windows 上会因目标被别的进程短暂打开而
        # PermissionError（这个目录在同步盘 / 只读挂载里，实测碰到过一次），
        # 重试几乎总能过。
        for attempt in (1, 2, 3):
            try:
                os.replace(tmp, config.AUTH_SESSION_FILE)   # 原子替换，别留半个文件
                return
            except OSError:
                if attempt == 3:
                    raise
                time.sleep(0.05)
    except OSError as exc:
        # 不能静默：写不进去意味着「内存里已撤销的 token 还留在文件里」，
        # 下次重启 `_load()` 会把它当有效会话复活 —— 这是「登出了却还能用」。
        # 记下时间点，下次请求立刻再试一次（不要等 60 秒节流）。
        _LAST_SAVE = 0.0
        print(f'[auth] 会话落盘失败，稍后重试（{type(exc).__name__}: {exc}）')


def issue(ip: str = '', ua: str = '') -> str:
    """登录成功：发一个新 token。ip / ua 一起记下来（只作记录，不参与校验）。"""
    _load()
    now = time.time()
    token = secrets.token_urlsafe(32)
    _SESS[token] = {'created': now, 'seen': now,
                    'ip': (ip or '')[:_IP_MAX], 'ua': (ua or '')[:_UA_MAX]}
    # 顺手清掉已经过期的，免得文件越攒越大
    for key in [k for k, v in _SESS.items() if not _alive(v, now)]:
        _SESS.pop(key, None)
    _save(force=True)
    return token


def verify(token: str) -> bool:
    """校验并滑动续期（同时受 idle 和 max 两个上限约束）。"""
    if not token:
        return False
    _load()
    rec = _SESS.get(token)
    if not rec:
        return False
    now = time.time()
    if not _alive(rec, now):
        _SESS.pop(token, None)
        _save(force=True)
        return False
    rec['seen'] = now
    _save()
    return True


def revoke(token: str) -> None:
    """撤销会话，并且**无条件落盘**。

    只在 `pop` 成功时才写文件是不够的：文件里可能存在「内存里没有」的记录
    （比如别处改过这个文件）。那种记录不落盘就永远清不掉，而且下次 `_load()`
    还会把它当成有效会话复活 —— 登出了却能用的最坏情况就是这样来的。
    """
    _load()
    _SESS.pop(token or '', None)
    _save(force=True)


def remaining(token: str) -> int:
    """这次会话还能闲多久（秒）。给前端显示倒计时用。"""
    _load()
    rec = _SESS.get(token or '')
    if not rec:
        return 0
    now = time.time()
    idle_left = config.AUTH_IDLE_TTL - (now - rec.get('seen', now))
    max_left = config.AUTH_MAX_TTL - (now - rec.get('created', now))
    return max(0, int(min(idle_left, max_left)))


# ---------------------------------------------------------------- 登录限速
# ip -> {'fails': 连续失败次数, 'until': 锁到什么时刻}
_FAILS: dict[str, dict[str, float]] = {}


def _client_ip(request: Request) -> str:
    """访客 IP。部署在 cloudflared / nginx 后面时才看转发头。

    默认**不看**转发头：任何客户端都能自己写 `CF-Connecting-IP`，
    无条件信任等于把登录限速变成摆设（换一个假 IP 就是一次新额度）。
    只有 `SF_TRUST_PROXY=1` 且 TCP 对端落在 `SF_TRUST_PROXY_FROM` 网段内时才采信。
    """
    peer = request.client.host if request.client else '-'
    if not config.TRUST_PROXY or not peer or peer == '-':
        return peer
    try:
        addr = ipaddress.ip_address(peer)
    except ValueError:
        return peer
    if not any(addr in net for net in config.TRUST_PROXY_NETS):
        return peer                      # 对端不是可信代理 → 当成伪造，忽略头
    for name in config.TRUST_PROXY_HEADERS:
        raw = request.headers.get(name)
        if not raw:
            continue
        candidate = raw.split(',')[0].strip()   # 链式代理取第一个
        try:
            ipaddress.ip_address(candidate)     # 不是合法 IP 就别用它
        except ValueError:
            continue
        return candidate[:64]
    return peer


def _locked_for(ip: str) -> int:
    """还要锁多少秒。0 = 没锁。"""
    rec = _FAILS.get(ip)
    if not rec:
        return 0
    left = rec.get('until', 0) - time.time()
    return max(0, int(left)) if left > 0 else 0


def _record_fail(ip: str) -> int:
    """记一次失败，够次数就锁。返回锁定秒数（0 = 还没到锁的程度）。"""
    rec = _FAILS.setdefault(ip, {'fails': 0, 'until': 0})
    rec['fails'] = rec.get('fails', 0) + 1
    over = int(rec['fails']) - config.AUTH_FAIL_LIMIT
    if over < 0:
        return 0
    # 起始 AUTH_LOCK_SECONDS 秒，每再错一次翻倍，封顶 AUTH_LOCK_MAX（默认 300）：
    # 60 → 120 → 240 → 300 → 300 …
    # 锁定期间请求被直接拒绝、不计数，所以必须「等锁过期后再错一次」才进一级。
    wait = min(config.AUTH_LOCK_SECONDS * (2 ** over), config.AUTH_LOCK_MAX)
    rec['until'] = time.time() + wait
    return wait


def _clear_fail(ip: str) -> None:
    _FAILS.pop(ip, None)


def key_ok(value: str) -> bool:
    """密钥比对。用 compare_digest 而不是 ==，避免按字节比对的时序差。"""
    if not value:
        return False
    return hmac.compare_digest(value, config.AUTH_KEY)


# ---------------------------------------------------------------- 中间件用
def _next_path(request: Request) -> str:
    """登录后要跳回哪里：只取路径部分，绝不带上 scheme / host。"""
    return request.url.path + (f'?{request.url.query}' if request.url.query else '')


async def gate(request: Request, call_next):
    """鉴权总闸。注册成**最外层**中间件，任何业务逻辑之前先过这里。"""
    path = request.url.path

    if path in OPEN_PATHS or path.startswith(OPEN_PREFIXES):
        return await call_next(request)

    token = request.cookies.get(config.AUTH_COOKIE, '')
    if verify(token):
        return await call_next(request)

    ip = _client_ip(request)

    # 脚本通道：请求头带密钥即可，不建会话（curl / 自动化用这条）。
    # **限速对这条也要生效**，否则随便写个脚本用头去试，登录接口那套锁就形同虚设。
    header_key = request.headers.get(config.AUTH_HEADER, '')
    if header_key:
        locked = _locked_for(ip)
        if locked:
            return _deny(request, 429, f'尝试次数过多，请 {locked} 秒后再试',
                         headers={'Retry-After': str(locked)})
        if key_ok(header_key):
            _clear_fail(ip)
            return await call_next(request)
        _record_fail(ip)          # 头里带错密钥，和登录表单一起记失败

    return _deny(request)


def _deny(request: Request, status: int = 401, detail: str = '', headers: dict | None = None):
    """没通过时的两种回法：接口给 JSON，页面给跳转。

    接口也跳登录页的话，`fetch` 会跟到 `/login` 拿到 200 + HTML，
    直到 `JSON.parse` 才炸 —— 报错信息完全指不出"你没登录"。
    """
    if request.url.path.startswith('/api/'):
        return JSONResponse({'detail': detail or '未登录或会话已过期'},
                            status_code=status,
                            headers={'Cache-Control': 'no-store', **(headers or {})})
    return RedirectResponse(f'/login?next={quote(_next_path(request))}', status_code=302)


# ---------------------------------------------------------------- 接口与页面
@router.get('/login', include_in_schema=False)
async def login_page() -> FileResponse:
    """登录页。自包含（CSS/JS 全内联），所以未登录也能正常渲染。"""
    return FileResponse(config.STATIC_DIR / 'login.html',
                        headers={'Cache-Control': 'no-store'})


@router.post('/api/auth/login', summary='用密钥换一个会话')
async def login(request: Request) -> JSONResponse:
    ip = _client_ip(request)
    locked = _locked_for(ip)
    if locked:
        return JSONResponse({'detail': f'尝试次数过多，请 {locked} 秒后再试'},
                            status_code=429, headers={'Retry-After': str(locked)})

    try:
        body: Any = await request.json()
    except ValueError:
        body = {}
    value = str((body or {}).get('key') or '') if isinstance(body, dict) else ''

    if not key_ok(value):
        wait = _record_fail(ip)
        msg = f'密钥错误，请重试（{wait} 秒内不再接受尝试）' if wait else '密钥错误，请重试'
        return JSONResponse({'detail': msg}, status_code=401,
                            headers={'Cache-Control': 'no-store'})

    _clear_fail(ip)
    token = issue(ip, request.headers.get('user-agent', ''))
    resp = JSONResponse({'ok': True, 'expires_in': config.AUTH_IDLE_TTL},
                        headers={'Cache-Control': 'no-store'})
    # Max-Age 用「硬上限」而不是 idle：idle 是服务端算的，
    # 客户端提前把 cookie 丢掉的话，服务端续期就没意义了。
    # secure 跟着部署形态走：本地 http 开了会让浏览器丢 cookie，所以默认关
    resp.set_cookie(config.AUTH_COOKIE, token,
                    max_age=config.AUTH_MAX_TTL,
                    httponly=True, samesite='strict', path='/',
                    secure=config.COOKIE_SECURE)
    return resp


@router.post('/api/auth/logout', summary='退出登录')
async def logout(request: Request) -> JSONResponse:
    revoke(request.cookies.get(config.AUTH_COOKIE, ''))
    resp = JSONResponse({'ok': True})
    resp.delete_cookie(config.AUTH_COOKIE, path='/')
    return resp


@router.get('/api/auth/me', summary='当前会话状态（登录页用来避免重复登录）')
async def me(request: Request) -> dict:
    token = request.cookies.get(config.AUTH_COOKIE, '')
    ok = verify(token)
    # `ip` 是服务端看到的来源地址 —— 排查「为什么这个会话不是我的」时先看它
    return {'authed': ok, 'expires_in': remaining(token) if ok else 0,
            'idle_ttl': config.AUTH_IDLE_TTL,
            'ip': _client_ip(request) if ok else ''}
