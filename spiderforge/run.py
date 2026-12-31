# -*- coding: utf-8 -*-
# -------------------------------------------------
# File:          run.py
# IDE:           PyCharm
# Description:   SpiderForge 启动入口（FastAPI 装配 + 异常处理 + 中间件 + uvicorn.run）
# Author:        Rice
# date:          2026/11/13
# -------------------------------------------------
"""启动：

    cd spiderforge && ../.venv/Scripts/python.exe run.py

    # 或者（任意 cwd）
    ../.venv/Scripts/python.exe spiderforge/run.py

依赖方向单向：
`run → codes/data/exec/forge/ops 的 *_router → store / jobs / config`，
`exec → platform_api（子进程侧）→ store.store_utils`。
"""
import logging
import sys
import time
import traceback
from contextlib import asynccontextmanager
from pathlib import Path

# 允许从任意目录执行（IDE 里 Run 通常 cwd 不对）：把本项目目录放进 sys.path
ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import uvicorn  # noqa: E402
from fastapi import FastAPI, Request  # noqa: E402
from fastapi.exceptions import RequestValidationError  # noqa: E402
from fastapi.openapi.docs import get_swagger_ui_html  # noqa: E402
from fastapi.responses import JSONResponse  # noqa: E402
from fastapi.staticfiles import StaticFiles  # noqa: E402
from starlette.exceptions import HTTPException as StarletteHTTPException  # noqa: E402

import auth_gate  # noqa: E402
import config  # noqa: E402
from auth_lib import auth_router  # noqa: E402
from codes import codes_router  # noqa: E402
from cs_logger import LoggerHandler, setup_root_logger  # noqa: E402
from data import data_router  # noqa: E402
from exec import exec_router  # noqa: E402
from forge import forge_router  # noqa: E402
from ops import ops_router  # noqa: E402
from snippets import snippets_router  # noqa: E402
from store import es_health, store  # noqa: E402

setup_root_logger()
logger = LoggerHandler()


@asynccontextmanager
async def lifespan(_app: FastAPI):
    """启动时探一次 ES 并建索引（幂等）。ES 没起来只告警，不拖累整个服务。

    先探再建：ES 挂着时直接 store.init() 会走客户端的 3 次重试，刷一屏 traceback，
    而且等了也不成功。探一次（1.5 秒超时、不重试）快得多。
    """
    health = es_health(force=True)
    if health['ok']:
        try:
            store.init()   # 幂等；es_health 首次成功时也会补一次
        except Exception as exc:  # noqa: BLE001
            logger.error(msg=f'建索引失败：{exc}')
        logger.info(msg=f'Elasticsearch 就绪 | {config.ES_URL} · '
                        f"{health['cluster']} {health['version']}")
    else:
        logger.error(msg=f"连不上 Elasticsearch：{health['error']}")
        logger.error(msg='先启动 ES(elasticsearch.bat), 起来后页面会自动恢复，不用重启应用')
    yield


# ---------------------------------------------------------------- /docs 加速
# FastAPI 的 /docs 默认从 cdn.jsdelivr.net 取 swagger-ui 的 js/css，这台机器上不通，
# 页面会是空白的。这里只把两个静态地址换成国内可用的 CDN（staticfile），
# 项目里不存任何前端资源 —— 换 CDN 就改这两行。
SWAGGER_JS = 'https://cdn.staticfile.net/swagger-ui/5.1.0/swagger-ui-bundle.min.js'
SWAGGER_CSS = 'https://cdn.staticfile.net/swagger-ui/5.1.0/swagger-ui.min.css'
# 默认图标也在外网（fastapi.tiangolo.com），给一个内联空图标，省一次请求
SWAGGER_FAVICON = ('data:image/svg+xml,'
                   '%3Csvg xmlns=%22http://www.w3.org/2000/svg%22 viewBox=%220 0 16 16%22%3E%3C/svg%3E')


def swagger_monkey_patch(*args, **kwargs):
    """把 swagger-ui 的静态资源地址换成国内 CDN。

    用改 `kwargs` 而不是重复传参：FastAPI 自己也会传 `swagger_js_url` 之类的键，
    直接写在调用里会 `TypeError: got multiple values`。
    """
    kwargs['swagger_js_url'] = SWAGGER_JS
    kwargs['swagger_css_url'] = SWAGGER_CSS
    kwargs['swagger_favicon_url'] = SWAGGER_FAVICON
    return get_swagger_ui_html(*args, **kwargs)


# 两处都要接：`fastapi.applications` 是 `from ...docs import get_swagger_ui_html`
# 直接绑定的，只改 `fastapi.openapi.docs` 那份，实际渲染走的还是默认 CDN。
import fastapi.applications as _fa_app  # noqa: E402
import fastapi.openapi.docs as _fa_docs  # noqa: E402

_fa_docs.get_swagger_ui_html = swagger_monkey_patch
_fa_app.get_swagger_ui_html = swagger_monkey_patch


spiderforge = FastAPI(
    title='SpiderForge · 采集工坊',
    description='可视化配置生成采集代码 → 子进程执行 → 数据入 Elasticsearch',
    version='1.0.0',
    lifespan=lifespan,
)
# 这里原来有一条 `CORSMiddleware(allow_origins=['*'])`，2026-12-08 加鉴权时删掉了。
# 理由：页面和接口同源，本来不需要 CORS；而通配符唯一的作用是让**任意网页**
# 都能读本站接口（配合 /api/run/test 就是「打开恶意页面 → 在你机器上执行代码」）。
# 加了会话 cookie 之后通配符更是自相矛盾：浏览器不会给 `*` 的响应带凭据。


@spiderforge.exception_handler(StarletteHTTPException)
async def http_exception_handler(request: Request, exc: StarletteHTTPException):
    """统一异常响应：前端都按 JSON 解析，所以不返回纯文本。"""
    logger.warning(msg=f'{request.method} {request.url.path} → {exc.status_code} {exc.detail}')
    return JSONResponse({'detail': exc.detail}, status_code=exc.status_code, headers=exc.headers)


@spiderforge.exception_handler(RequestValidationError)
async def validation_exception_handler(request: Request, exc: RequestValidationError):
    logger.warning(msg=f'{request.method} {request.url.path} 参数不合法: {exc.errors()[:1]}')
    # pydantic v2 的 ctx 里可能带异常对象（如 field_validator 抛出的 ValueError），
    # 直接 JSONResponse 会二次 TypeError；展示前统一转成字符串。
    errors: list[dict] = []
    for err in exc.errors()[:3]:
        item = {key: value for key, value in err.items() if key != 'url'}
        ctx = item.get('ctx')
        if isinstance(ctx, dict):
            item['ctx'] = {str(k): str(v) for k, v in ctx.items()}
        errors.append(item)
    msg = next((e.get('msg') for e in errors if e.get('msg')), '请求参数不合法')
    return JSONResponse({'detail': msg, 'errors': errors}, status_code=422)


@spiderforge.exception_handler(Exception)
async def unhandled_exception_handler(request: Request, exc: Exception):
    """没被前面几层接住的异常：回一份带类型和位置的 JSON，别再是纯文本 500。

    Starlette 默认兜底是 `PlainTextResponse("Internal Server Error")` ——
    既没有异常类型也没有 traceback，前端只能看到「HTTP 500」，等于没信息。
    这里把「哪一行炸的」也带出去，排查时不用再去翻服务端日志。
    """
    frames = traceback.extract_tb(exc.__traceback__)
    # 最深的一帧往往是库内部（elasticsearch/_base.py:351 之类），对排查没用；
    # 优先摘「本项目里的最深一帧」，那才是真正该看的那行
    mine = [f for f in frames if config.BASE_DIR in Path(f.filename).resolve().parents]
    pick = (mine or frames or [None])[-1]
    where = f'{Path(pick.filename).name}:{pick.lineno} in {pick.name}' if pick else ''
    detail = f'{type(exc).__name__}: {exc}'
    # 只留最后 40 行：format_exception 返回的是「按帧分块」的列表，单块里可能好几行，
    # 直接切列表会切出 100+ 行；先拼成整串再按行切，保证长度可控
    lines = ''.join(traceback.format_exception(type(exc), exc, exc.__traceback__)).rstrip().splitlines()
    tail = ("…\n" if len(lines) > 40 else '') + "\n".join(lines[-40:])
    # 服务端只记一行（带出错位置）：完整 traceback uvicorn 会自己打一遍，
    # 再抄一份只会让控制台刷两屏
    logger.error(msg=f'{request.method} {request.url.path} → 500 {detail} @ {where}')
    return JSONResponse({'detail': detail,
                         'error': {'type': type(exc).__name__, 'where': where},
                         'traceback': tail}, status_code=500)


# 真正要读 / 写 Elasticsearch 的接口（按前缀匹配）。没列在这里的一律不拦：
#   /api/generate    配置 → 代码，纯函数
#   /api/preview     加载页面，子进程抓目标站
#   /api/run/test    快速测试，不查库（code_id=0）
#   /api/config      返回生成器默认值
#   /api/health      探测接口自己处理
# 新增接口默认「不需要 ES」，要拦就往这里加。
ES_API_PREFIXES = ('/api/codes', '/api/data', '/api/trends', '/api/meta', '/api/snippets', '/api/auth-lib')


def _needs_es(path: str) -> bool:
    return any(path == p or path.startswith(p + '/') for p in ES_API_PREFIXES)


@spiderforge.middleware('http')
async def static_no_cache(request: Request, call_next):
    """静态资源一律 no-cache：改了前端刷新就生效。

    StaticFiles 默认不发 Cache-Control，浏览器会按启发式缓存，改完 js/css 刷新还可能
    拿到旧文件（改 picker.js 时就踩过：注入的还是几十秒前的版本）。
    """
    response = await call_next(request)
    if request.url.path.startswith('/static/'):
        response.headers['Cache-Control'] = 'no-cache, must-revalidate'
    return response


@spiderforge.middleware('http')
async def require_elasticsearch(request: Request, call_next):
    """只有**真的要读写 Elasticsearch** 的接口，在 ES 不可用时返回 503。

    其余接口一律放行 —— 生成代码、加载页面、快速测试都不碰库，ES 挂了也该能用，
    不然「只想跑一段代码看看」都会被人挡在门外。

    页面本身（/ /list /editor /detail）也照常打开：得让人看到「连不上 ES」的提示，
    而不是一片白屏。
    """
    path = request.url.path
    if _needs_es(path):
        health = es_health()
        if not health['ok']:
            logger.error(msg=f"{request.method} {path} → 503 ES 不可用: {health['error']}")
            return JSONResponse(
                {'detail': f"ES 状态异常：{health['error']}",
                 'es': {'ok': False, 'url': health['url'], 'error': health['error']}},
                status_code=503)
    return await call_next(request)


@spiderforge.middleware('http')
async def add_process_time_header(request: Request, call_next):
    """所有响应加 X-Process-Time；只给 /api/* 记访问日志（页面和静态资源太吵）。"""
    start = time.perf_counter()
    response = await call_next(request)
    cost = time.perf_counter() - start
    response.headers['X-Process-Time'] = f'{cost:.4f}'
    if request.url.path.startswith('/api/'):
        client = f'{request.client.host}:{request.client.port}' if request.client else '-'
        logger.info(msg=(f'{cost:.3f}s | {client} | {request.method} '
                         f'{request.url.path} {response.status_code}'))
    return response


@spiderforge.middleware('http')
async def require_auth(request: Request, call_next):
    """鉴权总闸。**必须是最后注册的中间件（= 最外层）**：Starlette 的
    `add_middleware` 是 LIFO，最后加的在最外面，这样它能在
    ES 检查、静态缓存头、耗时统计之前就把未登录的请求挡掉。
    """
    response = await auth_gate.gate(request, call_next)
    if response.status_code in (401, 302) and request.url.path.startswith('/api/'):
        client = f'{request.client.host}:{request.client.port}' if request.client else '-'
        logger.warning(msg=f'{client} | {request.method} {request.url.path} → {response.status_code} 未登录')
    return response


spiderforge.include_router(auth_gate.router)
spiderforge.include_router(codes_router)
spiderforge.include_router(data_router)
spiderforge.include_router(exec_router)
spiderforge.include_router(forge_router)
spiderforge.include_router(ops_router)
spiderforge.include_router(snippets_router)
spiderforge.include_router(auth_router)
spiderforge.mount('/static', StaticFiles(directory=str(config.STATIC_DIR)), name='static')


if __name__ == '__main__':
    settings = {'host': config.HOST, 'port': config.PORT, 'workers': 1}
    _key_tip = ('【还在用默认密钥，建议改 config.AUTH_KEY 或设 SF_AUTH_KEY】'
                if config.AUTH_KEY == 'sf-change-me-2026' else '已自定义')
    logger.info(msg=(
        f"\nworkers    : {settings['workers']}"
        f"\n执行解释器   : {config.worker_python()}"
        f"\nES         : {config.ES_URL}"
        f"\n并发上限     : {config.MAX_CONCURRENCY}"
        f"\n鉴权密钥     : {_key_tip}"
        f"\n接口文档     : http://{settings['host']}:{settings['port']}/docs（需登录）"
        f"\nUvicorn running on http://{settings['host']}:{settings['port']} (Press CTRL+C to quit)"
        f"\n{'*' * 77}"))
    logging.getLogger('uvicorn.error').setLevel(logging.WARNING)
    # 直接传 app 对象：workers=1 时不需要 import string，否则 uvicorn 会把 "run"
    # 当成新模块再导入一次（日志 banner、setup_root_logger 全跑两遍，__main__ 这份 app 白建）
    uvicorn.run(spiderforge, host=settings['host'], port=settings['port'], workers=settings['workers'], log_config=None)
