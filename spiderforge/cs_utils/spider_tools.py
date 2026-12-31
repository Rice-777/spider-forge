"""
-------------------------------------------------
File:          spider_tools
IDE:           PyCharm
Description:   可选的反爬 / 浏览辅助接口封装：
               - spider_api（7777）：执行 JS / 加解密 / 验证码 / 滑块；
               - browser_pwr_api（3333）：浏览器渲染 / 代发 requests 请求。
               都跑在独立的容器服务里，跟本项目的默认流程没关系，
               这里只是放着备用：需要时由使用者在自定义代码 / before_save 里自己 import。
Author:        rice
date:          2026/12/17 17:28
-------------------------------------------------

用法示例（生成脚本 / before_save 里）：

    from cs_utils.spider_tools import exec_js, encrypt_or_decrypt, verify_code, slide_match
    from cs_utils.spider_tools import renderer, code_proxy_requests

    sign = exec_js(js_code, 'get("abc")')                # 执行 JS，返回结果字符串
    token = encrypt_or_decrypt(1, 'abc', key=k, iv=v)    # AES 加密（1=AES 2=DES 3=RSA 4=SM3 5=SM4 6=SM2 7=EMJ）
    text = verify_code(img_bytes)                        # 字符验证码识别（bytes 自动走 base64）
    pos = slide_match(block_bytes, canvas_bytes)         # 滑块识别，返回 dict

    # 浏览器渲染（Playwright，返回接口的 result；通常是 ret_data 列表）
    result = renderer("url = 'https://example.com/login'\n"
                      "new_page.goto(url)\n"
                      "new_page.wait_for_load_state('networkidle')\n"
                      "ret_data.append({'html': new_page.content()})", render_mode=0)
    # 代发 requests 请求（GET/POST，支持 headers/cookies/params/data）
    resp = code_proxy_requests('https://example.com/list', headers={'User-Agent': '...'})
    print(resp['status_code'], resp['result'])

注意：
- 默认地址：`SF_SPIDER_API_URL`（7777，默认 http://127.0.0.1:7777）、
  `SF_PWR_API_URL`（3333，默认 http://127.0.0.1:3333）。
  两个环境变量都支持用逗号配多个地址（如 http://a:7777,http://b:7777），多容器部署时每次调用随机选一个。
- 失败统一抛 RuntimeError（带接口 msg），需要容错就自己 try/except。
"""
import base64
import os
import random

import requests

# spider_api 默认地址；可用环境变量 SF_SPIDER_API_URL 覆盖
BASE_URLS = [u.strip().rstrip('/') for u in
             os.environ.get('SF_SPIDER_API_URL', 'http://127.0.0.1:7777').split(',') if u.strip()] or ['http://127.0.0.1:7777']
# browser_pwr_api（/renderer、/code_proxy_requests）默认地址；SF_PWR_API_URL 覆盖
PWR_BASE_URLS = [u.strip().rstrip('/') for u in
                 os.environ.get('SF_PWR_API_URL', 'http://127.0.0.1:3333').split(',') if u.strip()] or ['http://127.0.0.1:3333']

# encry_alg_type 枚举
AES, DES, RSA, SM3, SM4, SM2, EMJ = 1, 2, 3, 4, 5, 6, 7

# 加解密串编码：1=hex，2=base64
HEX, BASE64 = 1, 2


def pick_base_url(_urls):
    """从地址列表里随机挑一个（多容器负载均衡；只有一个就直接返回它）。"""
    if not _urls:
        raise ValueError('地址列表不能为空')
    if len(_urls) == 1:
        return _urls[0]
    return random.choice(_urls)


def _post_json(base, path, payload, timeout=77):
    """POST JSON 到指定服务；网络/HTTP 错误直接抛。"""
    url = str(base).rstrip('/') + path
    resp = requests.post(url, json=payload, timeout=timeout)
    resp.raise_for_status()
    return resp.json()


def _post(path, payload, base_url=None, timeout=77):
    """POST JSON 到 spider_api；网络/HTTP 错误直接抛。"""
    return _post_json(base_url or pick_base_url(BASE_URLS), path, payload, timeout)


def exec_js(js_code, func_call, marked='', base_url=None, timeout=77):
    """执行 JS：`js_code` 是整段 JS 代码，`func_call` 是调用表达式（如 `a("123")`）。"""
    data = _post('/exec_js/get_execjs_result',
                 {'js_code': js_code, 'func_call': func_call, 'marked': marked},
                 base_url, timeout)
    if data.get('msg') != 'ok!':
        raise RuntimeError(f'exec_js 失败：{data.get("msg")}')
    return data.get('result')


def encrypt_or_decrypt(encry_alg_type, encrypt_or_decrypt_value, key, iv='null',
                       encoding_type=HEX, is_encrypt=True, mode='CBC',
                       marked='', base_url=None, timeout=77):
    """加解密。

    encry_alg_type：1=AES, 2=DES, 3=RSA, 4=SM3, 5=SM4, 6=SM2, 7=EMJ
    encoding_type：1=hex, 2=base64
    iv：没有就传 'null'（字符串）；mode：CBC / ECB / C1C2C3 / C1C3C2（SM2/SM4 等按接口支持）
    """
    data = _post('/encrypt_algorithm/get_encrypt_or_decrypt_result', {
        'encry_alg_type': encry_alg_type,
        'encoding_type': encoding_type,
        'encrypt_or_decrypt_value': encrypt_or_decrypt_value,
        'key': key,
        'iv': iv,
        'mode': mode,
        'is_encrypt': is_encrypt,
        'marked': marked,
    }, base_url, timeout)
    if data.get('msg') != 'ok!':
        raise RuntimeError(f'encrypt_or_decrypt 失败：{data.get("msg")}')
    return data.get('result')


def _guess_type(value, default=3):
    """自动判断接口的 type：http(s) 链接 → 1（URL），bytes → 3（base64），其余按传入的 default。"""
    if isinstance(value, (bytes, bytearray)):
        return 3
    if isinstance(value, str) and value.startswith(('http://', 'https://')):
        return 1
    return default


def verify_code(verify_value, type=None, white_border=0, old_version=False,
                marked='', base_url=None, timeout=77):
    """字符验证码识别（ddddocr），返回识别出的字符串。

    `verify_value` 可以是：
    - 图片 URL 字符串（自动 type=1）
    - 图片字节 `bytes`（自动 base64 + type=3）
    - base64 字符串（自动 type=3）
    也可以显式传 `type`（1 URL / 2 原始字节字符串 / 3 base64）；`white_border` 可试 7 提高识别率。
    """
    if isinstance(verify_value, (bytes, bytearray)):
        verify_value = base64.b64encode(bytes(verify_value)).decode('utf-8')
    payload_type = type or _guess_type(verify_value)
    data = _post('/verify_code/get_dddd_ocr_code', {
        'type': payload_type,
        'verify_value': verify_value,
        'white_border': white_border,
        'old_version': old_version,
        'marked': marked,
    }, base_url, timeout)
    if data.get('msg') != 'ok!':
        raise RuntimeError(f'verify_code 失败：{data.get("msg")}')
    return data.get('response_code')


def slide_match(block_value, canvas_value, type=None, old_version=False,
                marked='', base_url=None, timeout=77):
    """滑块验证识别，返回 response_info（dict，最常见的键是 target）。

    `block_value` / `canvas_value` 支持 URL（自动 type=1）、bytes（自动 base64 + type=3）
    或 base64 字符串（type=3）；也可以显式传 `type`（1 URL / 2 原始字节字符串 / 3 base64）。
    """
    if isinstance(block_value, (bytes, bytearray)):
        block_value = base64.b64encode(bytes(block_value)).decode('utf-8')
    if isinstance(canvas_value, (bytes, bytearray)):
        canvas_value = base64.b64encode(bytes(canvas_value)).decode('utf-8')
    payload_type = type or _guess_type(block_value)
    data = _post('/verify_code/get_slide_match', {
        'type': payload_type,
        'block_value': block_value,
        'canvas_value': canvas_value,
        'old_version': old_version,
        'marked': marked,
    }, base_url, timeout)
    if data.get('msg') != 'ok!':
        raise RuntimeError(f'slide_match 失败：{data.get("msg")}')
    return data.get('response_info')


def renderer(code, marked='', render_mode=0, base_url=None, timeout=77):
    """浏览器渲染（browser_pwr_api `POST /renderer`）：执行 Playwright 操作代码，返回 `result`。

    `code` 是在服务端 Chromium 页面上跑的一段 Python/Playwright 代码，可用服务端预置的
    `new_page` / `context` / `ret_data` 等（示例见接口文档）。最常见的写法是：
        new_page.goto(url)
        new_page.wait_for_load_state('networkidle')
        ret_data.append({'html': new_page.content()})
    返回值就是接口的 `result`：字符串，或 list（通常是 `ret_data` 里的 dict 列表）。
    `render_mode`：0=pure, 1=stealth, 2=customize, 3=undetected。
    `result` 为 `'__error_result__'` 或 None 时抛 `RuntimeError`（带接口 msg）。
    """
    data = _post_json(base_url or pick_base_url(PWR_BASE_URLS), '/renderer', {
        'code': code,
        'marked': marked,
        'render_mode': int(render_mode),
    }, timeout)
    result = data.get('result')
    if result == '__error_result__' or result is None:
        raise RuntimeError(f'renderer 失败：{data.get("msg") or "unknown"}')
    return result


def code_proxy_requests(url, request_type=1, headers=None, cookies=None, params=None,
                        data=None, post_to_json=False, time_out=77,
                        max_retry_count=3, marked='', base_url=None, timeout=None):
    """代发 requests 请求（browser_pwr_api `POST /code_proxy_requests`，支持 GET/POST）。

    `request_type`：1=GET，2=POST；`headers` / `cookies` / `params` / `data` 都传 dict；
    `post_to_json=True` 时 `data` 以 JSON 发送（默认表单）。
    `time_out` 是服务端单次请求超时（≤77 秒），`max_retry_count` 是失败重试次数（≤5）。
    返回 `{'status_code': int, 'result': 响应体(str 或 dict), 'msg': ..., 'request_count': int}`；
    `result` 为 `'__error_result__'` 时抛 `RuntimeError`（带 status_code / msg）。
    注意：4xx/5xx 也算“有响应”，不会抛错，自己看 `status_code`。
    """
    if timeout is None:
        timeout = max(float(time_out) + 15.0, 20.0)
    payload = {
        'url': url,
        'headers': dict(headers or {}),
        'request_type': int(request_type),
        'post_to_json': bool(post_to_json),
        'time_out': int(time_out),
        'max_retry_count': int(max_retry_count),
        'marked': marked,
    }
    if cookies is not None:
        payload['cookies'] = dict(cookies)
    if params is not None:
        payload['params'] = dict(params)
    if data is not None:
        payload['data'] = dict(data)
    resp = _post_json(base_url or pick_base_url(PWR_BASE_URLS), '/code_proxy_requests', payload, timeout)
    status_code = resp.get('status_code')
    result = resp.get('result')
    msg = resp.get('msg')
    if result == '__error_result__':
        raise RuntimeError(f'code_proxy_requests 失败：status={status_code} {msg}')
    return {
        'status_code': status_code,
        'result': result,
        'msg': msg,
        'request_count': resp.get('request_count'),
    }
