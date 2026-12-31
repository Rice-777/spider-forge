# -*- coding: utf-8 -*-
"""采集：BaseFetcher 负责默认头 / 重试 / 编码兜底，子类只实现 _send()。

第三方库全部在用到时才导入，所以只装了你实际使用的那个引擎也能跑；
"""

from __future__ import annotations

import asyncio
import random
import re
import time
from typing import Any

from .config import (
    DEFAULT_HEADERS,
    DEFAULTS,
    ERROR_DOMAIN,
    ERROR_PROXY,
    ERROR_RENDER,
    ERROR_SEND,
    ERROR_STATUS,
    normalize_config,
    site_domain,
    url_host,
)



def random_useragent() -> str | None:
    """随机取一个浏览器 UA（CONFIG["fake_useragent"] 打开时用）。

    没装 fake-useragent、或它取数据失败，都退回 None，让调用方用默认 UA —— 采集不因此中断。
    """
    try:
        from fake_useragent import UserAgent
    except ImportError:
        print("[fetcher] 没装 fake-useragent，已忽略 CONFIG['fake_useragent']")
        return None
    try:
        return UserAgent().random
    except Exception as exc:  # noqa: BLE001 —— 数据源异常 / 离线
        print(f'[fetcher] 随机 UA 生成失败，改用默认 UA：{exc}')
        return None


class BaseFetcher:
    """同步请求基类。"""

    engine = 'base'

    def __init__(self, config: dict[str, Any] | None = None) -> None:
        # 留着调用方那个 dict 的引用：发请求前把「只有运行时才知道的头 / 方法」写回去
        # （见 _sync_request_info）。请求参数本身不改，fetcher 只做转发。
        self.raw_config = config if isinstance(config, dict) else None
        self.config = normalize_config(config)
        self.set_up()

    def __call__(self, url: str | None = None) -> str:
        return self.get_data(url)

    def close(self) -> None:
        """释放持有的连接资源（默认无操作；httpx 子类会 close 它的 Client 连接池）。"""

    def __enter__(self):
        return self

    def __exit__(self, *exc_info) -> None:
        self.close()

    def set_up(self) -> None:
        """把 CONFIG 摊平成实例属性，请求头与默认头合并。"""
        headers = dict(DEFAULT_HEADERS)
        headers.update(self.config.get('headers') or {})
        cookies = self.config.get('cookies') or {}
        if cookies:
            # Cookie 本来就是请求头的一部分：显式配了 dict 就拼成一个 Cookie 头
            headers['Cookie'] = '; '.join(f'{key}={value}' for key, value in cookies.items())
        if self.config.get('fake_useragent'):
            agent = random_useragent()
            if agent:
                headers['User-Agent'] = agent
        self.headers = headers
        self.method = self.config['method']
        self.params = self.config['params']
        self.timeout = float(self.config.get('timeout') or 15.0)
        self.verify = bool(self.config.get('verify_ssl', True))
        self.retries = int(self.config.get('retries') or 0)
        self.delay = float(self.config.get('delay') or 0.0)
        # 上一次 get_data() 的纯网络耗时（秒），不含 delay；日志里显示的就是它
        self.last_elapsed = 0.0

    def body_kwargs(self) -> dict[str, Any]:
        """请求体：CONFIG["data"] 是 dict 时按 data_as_json 走 json= 或 data=；
        是字符串时原样发送（原始 body，data_as_json 不生效）。
        """
        if self.method in ('GET', 'HEAD'):
            return {}
        data = self.config.get('data')
        if not data:
            return {}
        if isinstance(data, str):
            return {'data': data}
        return {'json': data} if self.config.get('data_as_json', True) else {'data': data}

    def _sync_request_info(self) -> None:
        """把「只有发请求时才知道的东西」写回调用方传进来的 CONFIG（原地改，不换对象）。

        **只补两样**，请求参数本身（`url` / `params` / `data`）一律原封不动：

            method   'GET'     → 规范化后的方法（跟 requests 实际发的保持一致）
            headers  {...}     → 默认头 + Cookie + 随机 UA（配置里看不到，不记就查不到）

        为什么不把 `params` 并进 `url`：`build_fetcher` 只负责转发，不做「暗箱操作」。
        翻页器把页码放哪儿（url 模板 / params / 请求体）是配置自己的事，
        fetcher 照原样交给 requests —— 所以记录里看到的 url + params + data
        就是当时用的那份，拿去重放也是同一个请求。

        `headers` 是唯一的例外：默认头、Cookie 拼接、随机 UA 都是 fetcher 在发请求时
        才补上去的，不写回来，库里就只剩「配置里写了什么」，看不到真实请求头。
        """
        raw = self.raw_config
        if raw is None:
            return
        raw['method'] = self.method
        raw['headers'] = dict(self.headers)

    def _domain_error(self, target: str) -> str:
        """详情链接与列表页主域不一致且未 allow 跨域 → 返回 `DomainError: 详情 != 列表` 哨兵。

        基准 `CONFIG['_list_domain']` 由详情模板从当前数据行的 `payload_list.config.url` 注入
        （没注入 / 空 → 不拦）；`accept_different_domain=True` 直接放行。
        同一个主域的子域算同站（`api.xxx.com` 与 `www.xxx.com` 都算 `xxx.com`）。
        """
        if self.config.get('accept_different_domain'):
            return ''
        expected = str(self.config.get('_list_domain') or '').strip()
        if not expected:
            return ''
        detail_host, list_host = url_host(target), url_host(expected)
        detail_domain, list_domain = site_domain(detail_host), site_domain(list_host)
        if not detail_domain or not list_domain or detail_domain == list_domain:
            return ''
        return f'{ERROR_DOMAIN}: {detail_host or target} != {list_host or expected}'

    def get_data(self, url: str | None = None) -> str:
        """返回正文；失败返回 ERROR_* 哨兵，不抛异常。

        `self.last_elapsed` 是「纯网络耗时」（秒）：只累计 `_send()` 本身花的时间，
        **不含** `delay` 的等待、也不含重试之间的 sleep；重试多次会把每次尝试都加上。
        想统计「这一页总共花了多久」就自己在外面套 perf_counter。
        """
        target = url or self.config['url']
        self._sync_request_info()
        self.last_elapsed = 0.0
        blocked = self._domain_error(target)
        if blocked:              # 主域不一致：不发请求、不 sleep，直接返回哨兵
            return blocked
        result = ERROR_SEND
        for attempt in range(self.retries + 1):
            if self.delay:
                time.sleep(self.delay)
            started = time.perf_counter()
            try:
                response = self._send(target)
            except Exception as exc:  # 代理 / 连接 / TLS 失败
                result = f'{ERROR_SEND}: {exc}'
                continue
            finally:
                # 成功、失败、超时都要计：continue 之前一定会走到这里
                self.last_elapsed += time.perf_counter() - started
            if response is None:
                result = ERROR_PROXY
                continue
            if response.status_code == 200:
                return self._decode(response)
            result = f'{ERROR_STATUS}: {response.status_code}'
            print(f'[fetcher] HTTP {response.status_code}，第 {attempt + 1} 次尝试失败')
        return result

    # <meta charset="gbk"> / <?xml encoding="gbk" ?> 这类声明，前 4KB 足够
    META_CHARSET = re.compile(rb'''charset\s*=\s*["\']?\s*([\w-]+)''', re.I)

    def _decode(self, response: Any) -> str:
        """编码兜底：头部给了就用头部，否则看 meta，再依次试 utf-8 / gb18030。

        很多政府站、老站点是 GBK 且响应头不带 charset（requests 会当成 ISO-8859-1），
        直接按 utf-8 解会整页乱码，所以这里多兜两层。
        """
        raw = getattr(response, 'content', None)
        encoding = (getattr(response, 'encoding', None) or '').lower()
        if encoding and encoding not in ('iso-8859-1', 'ascii'):
            try:
                return raw.decode(encoding, 'replace') if isinstance(raw, bytes) else response.text
            except LookupError:
                pass

        if isinstance(raw, bytes):
            match = self.META_CHARSET.search(raw[:4096])
            if match:
                name = match.group(1).decode('ascii', 'ignore').lower()
                if name not in ('iso-8859-1', 'ascii'):
                    try:
                        return raw.decode(name, 'replace')
                    except LookupError:
                        pass
            for name in ('utf-8', 'gb18030'):
                try:
                    return raw.decode(name)
                except UnicodeDecodeError:
                    continue
            return raw.decode('utf-8', 'replace')
        return response.text

    def _send(self, url: str) -> Any:
        """发请求，子类实现。"""
        raise NotImplementedError


class AsyncBaseFetcher(BaseFetcher):
    """异步请求基类：重试逻辑和同步版一致，只是把 _send / sleep 变 await。"""

    async def __call__(self, url: str | None = None) -> str:  # type: ignore[override]
        return await self.get_data(url)

    async def aclose(self) -> None:
        """异步释放连接资源（默认无操作；httpx 异步子类会 aclose 它的 AsyncClient）。"""

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc_info) -> None:
        await self.aclose()

    async def get_data(self, url: str | None = None) -> str:  # type: ignore[override]
        target = url or self.config['url']
        self._sync_request_info()
        self.last_elapsed = 0.0
        blocked = self._domain_error(target)
        if blocked:              # 主域不一致：不发请求、不 sleep，直接返回哨兵
            return blocked
        result = ERROR_SEND
        for attempt in range(self.retries + 1):
            if self.delay:
                await asyncio.sleep(self.delay)
            started = time.perf_counter()
            try:
                response = await self._send(target)
            except Exception as exc:  # 代理 / 连接 / TLS 失败
                result = f'{ERROR_SEND}: {exc}'
                continue
            finally:
                self.last_elapsed += time.perf_counter() - started
            if response is None:
                result = ERROR_PROXY
                continue
            if response.status_code == 200:
                return self._decode(response)
            result = f'{ERROR_STATUS}: {response.status_code}'
            print(f'[fetcher] HTTP {response.status_code}，第 {attempt + 1} 次尝试失败')
        return result

    async def _send(self, url: str) -> Any:  # type: ignore[override]
        raise NotImplementedError


# --------------------------------------------------------------------------- #
# requests：生态最全，同步为主；异步用线程池包一层
# --------------------------------------------------------------------------- #
class _RequestsMixin:
    def _build_request(self, url: str) -> Any:
        import requests

        return requests.request(
            self.method,
            url,
            headers=self.headers,
            params=self.params,
            timeout=self.timeout,
            verify=self.verify,
            **self.body_kwargs(),
        )


class RequestsFetcher(_RequestsMixin, BaseFetcher):
    """requests 同步实现。"""

    engine = 'requests'

    def _send(self, url: str) -> Any:
        return self._build_request(url)


class AsyncRequestsFetcher(_RequestsMixin, AsyncBaseFetcher):
    """requests 没有原生异步，放进线程池执行。"""

    engine = 'requests'
    async_mode = True

    async def _send(self, url: str) -> Any:
        return await asyncio.to_thread(self._build_request, url)


# --------------------------------------------------------------------------- #
# curl_cffi：模拟浏览器 TLS 指纹，适合有反爬的站点
# --------------------------------------------------------------------------- #
class _CurlCffiMixin:
    def set_up(self) -> None:
        super().set_up()
        self.impersonate = self.config.get('impersonate') or 'chrome'

    def _kwargs(self) -> dict[str, Any]:
        return {
            'headers': self.headers,
            'params': self.params,
            'timeout': self.timeout,
            'verify': self.verify,
            'impersonate': self.impersonate,
            **self.body_kwargs(),
        }


class CurlCffiFetcher(_CurlCffiMixin, BaseFetcher):
    """curl_cffi 同步实现。"""

    engine = 'curl_cffi'

    def _send(self, url: str) -> Any:
        from curl_cffi import requests as cffi_requests

        with cffi_requests.Session() as session:
            return session.request(self.method, url, **self._kwargs())


class AsyncCurlCffiFetcher(_CurlCffiMixin, AsyncBaseFetcher):
    """curl_cffi 异步实现（AsyncSession）。"""

    engine = 'curl_cffi'
    async_mode = True

    async def _send(self, url: str) -> Any:
        from curl_cffi import requests as cffi_requests

        async with cffi_requests.AsyncSession() as session:
            return await session.request(self.method, url, **self._kwargs())


# --------------------------------------------------------------------------- #
# httpx：接口接近 requests，支持 HTTP/2 与连接池
# --------------------------------------------------------------------------- #
class _HttpxMixin:
    def _client_kwargs(self) -> dict[str, Any]:
        return {
            'timeout': self.timeout,
            'verify': self.verify,
            'follow_redirects': True,
            'headers': self.headers,
        }

    def body_kwargs(self) -> dict[str, Any]:
        """httpx 的 content= 只收 bytes，原始字符串请求体要额外编码。"""
        kwargs = super().body_kwargs()
        if isinstance(kwargs.get('data'), str):
            return {'content': kwargs['data'].encode('utf-8')}
        return kwargs

    def _build_request(self, url: str) -> Any:
        return self.client.request(self.method, url, params=self.params, **self.body_kwargs())


class HttpxFetcher(_HttpxMixin, BaseFetcher):
    """httpx 同步实现（Client 复用连接池）。"""

    engine = 'httpx'

    def set_up(self) -> None:
        super().set_up()
        import httpx

        self.client = httpx.Client(**self._client_kwargs())

    def _send(self, url: str) -> Any:
        return self._build_request(url)

    def close(self) -> None:
        """关闭 Client（释放连接池）；重复调用安全。"""
        client = getattr(self, 'client', None)
        if client is not None:
            client.close()


class AsyncHttpxFetcher(_HttpxMixin, AsyncBaseFetcher):
    """httpx 异步实现（AsyncClient）。"""

    engine = 'httpx'
    async_mode = True

    def set_up(self) -> None:
        super().set_up()
        import httpx

        self.client = httpx.AsyncClient(**self._client_kwargs())

    async def _send(self, url: str) -> Any:
        return await self._build_request(url)

    async def aclose(self) -> None:
        """关闭 AsyncClient（释放连接池）；重复调用安全。"""
        client = getattr(self, 'client', None)
        if client is not None:
            await client.aclose()


# --------------------------------------------------------------------------- #
# pwr_render：调用 browser_pwr_api（远程 Playwright / Chromium）渲染后拿 HTML
# --------------------------------------------------------------------------- #
def _pwr_render_urls(value: Any) -> list[str]:
    """Normalize explicit pwr_url (str / comma-separated str / list) to unique /renderer URLs."""
    if isinstance(value, (list, tuple, set)):
        parts = [str(item) for item in value]
    else:
        parts = str(value or '').split(',')
    urls: list[str] = []
    for part in parts:
        text = part.strip().rstrip('/')
        if not text:
            continue
        if not text.endswith('/renderer'):
            text += '/renderer'
        if text not in urls:
            urls.append(text)
    return urls


class PwrRenderFetcher(BaseFetcher):
    """浏览器渲染引擎：POST pwr_url（browser_pwr_api /renderer）拿渲染后的 HTML。

    它是同步引擎（没有异步实现）；重试 / delay / 主域校验 / last_elapsed 沿用 BaseFetcher
    的语义。失败统一返回 RenderError 哨兵（详情模板会自动写成 detail_status）。
    """

    engine = 'pwr_render'

    def set_up(self) -> None:
        super().set_up()
        try:
            mode = int(self.config.get('render_mode') or 0)
        except (TypeError, ValueError):
            mode = 0
        if mode not in (0, 1, 2, 3):
            print(f'[pwr_render] render_mode={mode!r} 不合法，已回退 0')
            mode = 0
        self.render_mode = mode

        self.pwr_urls = _pwr_render_urls(self.config.get('pwr_url') or DEFAULTS['pwr_url'])
        if not self.pwr_urls:
            self.pwr_urls = _pwr_render_urls(DEFAULTS['pwr_url'])
        self.pwr_url = self.pwr_urls[0]
        self.pwr_code = str(self.config.get('pwr_code') or '')

    def _pick_pwr_url(self) -> str:
        """Pick a /renderer URL for this attempt from the explicit CONFIG['pwr_url'] list."""
        return random.choice(self.pwr_urls)

    def _target_url(self, url: str) -> str:
        """翻页的 params 是配置在 CONFIG['params'] 里的，这里并进渲染地址的 query。"""
        if not self.params:
            return url
        from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

        parts = urlsplit(url)
        query = dict(parse_qsl(parts.query, keep_blank_values=True))
        query.update({str(k): str(v) for k, v in self.params.items()})
        return urlunsplit((parts.scheme, parts.netloc, parts.path,
                           urlencode(query), parts.fragment))

    def _build_code(self, target: str) -> str:
        """默认只做 goto + networkidle + 取整页 HTML；有 pwr_code 就用用户的代码。"""
        if self.pwr_code.strip():
            # 把当前页地址预置成变量 url，自定义代码可直接 new_page.goto(url)
            return f'url = {target!r}\n{self.pwr_code}'

        lines = [f'url = {target!r}']
        headers = self.config.get('headers') or {}
        if headers:
            lines.append(f'new_page.set_extra_http_headers({dict(headers)!r})')
        cookies = self.config.get('cookies') or {}
        if cookies:
            items = [{'name': str(k), 'value': str(v), 'url': target}
                     for k, v in cookies.items()]
            lines.append(f'context.add_cookies({items!r})')
        timeout_ms = max(1000, int(float(self.timeout or 15) * 1000))
        lines += [
            f'new_page.set_default_timeout({timeout_ms})',
            'new_page.goto(url)',
            "new_page.wait_for_load_state('networkidle')",
            "ret_data.append({'html': new_page.content()})",
        ]
        return '\n'.join(lines)

    def _render(self, target: str) -> str:
        """调用远程 /renderer，返回 HTML；任何失败都抛 RuntimeError（外层包成 RenderError）。"""
        import requests

        payload = {
            'code': self._build_code(target),
            'marked': f'pwr_render: {target}',
            'render_mode': self.render_mode,
        }
        # browser_pwr 服务端单次渲染总预算 45s；客户端多留一点余量，让服务端先报错回来
        http_timeout = max(float(self.timeout or 15) + 15.0, 55.0)
        response = requests.post(self._pick_pwr_url(), json=payload,
                                 timeout=http_timeout, verify=self.verify)
        if response.status_code != 200:
            raise RuntimeError(f'HTTP {response.status_code}: {response.text[:200]}')
        try:
            data = response.json()
        except ValueError:
            raise RuntimeError(f'响应不是 JSON: {response.text[:200]}')
        result = data.get('result')
        msg = str(data.get('msg') or '')
        if result == '__error_result__' or result is None:
            raise RuntimeError(msg or '渲染失败')
        if isinstance(result, list):
            for item in result:
                if isinstance(item, dict) and 'html' in item:
                    return str(item.get('html') or '')
            raise RuntimeError(f'result 里没有 html 字段（msg={msg}）')
        if isinstance(result, str):
            return result
        raise RuntimeError(f'无法识别的 result（msg={msg}）')

    def get_data(self, url: str | None = None) -> str:
        target = url or self.config['url']
        target = self._target_url(target)
        self._sync_request_info()
        self.last_elapsed = 0.0
        blocked = self._domain_error(target)
        if blocked:              # 详情跨主域：不发渲染请求
            return blocked
        result = ERROR_RENDER
        for attempt in range(self.retries + 1):
            if self.delay:
                time.sleep(self.delay)
            started = time.perf_counter()
            try:
                html = self._render(target)
            except Exception as exc:  # 渲染服务不可达 / 返回错误 / 页面脚本失败
                result = f'{ERROR_RENDER}: {exc}'
                print(f'[pwr_render] 第 {attempt + 1} 次渲染失败：{exc}')
                continue
            finally:
                self.last_elapsed += time.perf_counter() - started
            return html
        return result


# --------------------------------------------------------------------------- #
# 工厂：换引擎只改 CONFIG["engine"]
# --------------------------------------------------------------------------- #
FETCHERS: dict[str, type[BaseFetcher]] = {
    'requests': RequestsFetcher,
    'curl_cffi': CurlCffiFetcher,
    'httpx': HttpxFetcher,
    'pwr_render': PwrRenderFetcher,
}

ASYNC_FETCHERS: dict[str, type[AsyncBaseFetcher]] = {
    'requests': AsyncRequestsFetcher,
    'curl_cffi': AsyncCurlCffiFetcher,
    'httpx': AsyncHttpxFetcher,
}


def build_fetcher(config: dict[str, Any] | None = None) -> BaseFetcher:
    """按 CONFIG["engine"] 选同步实现，认不出就回退 requests。"""
    engine = str((config or {}).get('engine') or 'requests')
    if engine not in FETCHERS:
        print(f'[fetcher] 未识别的引擎 {engine!r}，回退到 requests')
    return FETCHERS.get(engine, RequestsFetcher)(config)


def build_async_fetcher(config: dict[str, Any] | None = None) -> AsyncBaseFetcher:
    """按 CONFIG["engine"] 选异步实现，认不出就回退 requests。"""
    engine = str((config or {}).get('engine') or 'requests')
    if engine not in ASYNC_FETCHERS:
        print(f'[fetcher] 未识别的引擎 {engine!r}，回退到 requests')
    return ASYNC_FETCHERS.get(engine, AsyncRequestsFetcher)(config)
