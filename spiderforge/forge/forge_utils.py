# -*- coding: utf-8 -*-
# -------------------------------------------------
# File:          forge_utils.py
# IDE:           PyCharm
# Description:   配置 → Python 采集脚本的渲染器
# Author:        Rice
# date:          2026/11/13
# -------------------------------------------------
"""把前端的可视化配置渲染成一份 Python 采集脚本。

脚本只有 CONFIG + main（约 45 行），采集/解析全部来自 `forge_core`：

    from forge_core import build_fetcher, build_parser, ...

改配置只动 CONFIG；换引擎 / 换解析只改 build_fetcher / build_parser 的选择，
这两个工厂函数在内核包里，脚本不用管。
"""

from __future__ import annotations

import ast
import datetime as _dt
import re
from typing import Any

from config import (ENGINE_LABELS, HOST, MARK_IMPORT as _MARK_IMPORT,
                    MARK_SAVE as _MARK_SAVE, MAX_PREVIEW_BYTES, PORT)
from forge_core import ATTR_LIKE, DEFAULTS, PAGE_DEFAULTS, PARSE_DEFAULTS

MODE_LABEL = {'lxml': 'lxml + XPath', 'json': 'json', 'none': '仅采集'}
INDENT = '    '
SEP = '# ' + '-' * 74

# hook 锚点：裸文本来自 `config`，这里补上引号 —— 写进脚本的是一个字符串表达式。
# 为什么用字符串字面量而不是注释：`strip_comments()` 会删掉注释和模块 docstring，
# 但不会删表达式语句 —— 所以标记能活下来，注释活不下来。
MARK_IMPORT = f"'{_MARK_IMPORT}'"
MARK_SAVE = f"'{_MARK_SAVE}'"

# 生成的代码默认不带注释（前端「保留注释」不勾选时）。
# 用 tokenize 而不是正则：字符串 / 三引号里出现的 `#` 不能被误伤。


def _drop_module_docstring(code: str) -> str:
    """去掉模块开头的 docstring（那串三引号说明）。

    它格式上是字符串表达式、不是 `#` 注释，所以 tokenize 不会碰它；但它同样只是
    "给人看的说明"，和注释一个性质，在"不保留注释"模式下一并去掉。
    副作用是顺带解决了「生成时间写进代码 → 两次生成无法 diff」：没有 docstring 就没有时间戳。
    """
    try:
        tree = ast.parse(code)
    except SyntaxError:
        return code                   # 解析不了就别动，宁可留着
    if not tree.body:
        return code
    first = tree.body[0]
    if not (isinstance(first, ast.Expr)
            and isinstance(first.value, ast.Constant)
            and isinstance(first.value.value, str)):
        return code                   # 开头不是字符串表达式 → 没有模块 docstring
    lines = code.splitlines(keepends=True)
    start = first.lineno - 1
    end = (first.end_lineno or first.lineno) - 1
    return ''.join(lines[:start] + lines[end + 1:])


def strip_comments(code: str) -> str:
    """删掉所有说明性内容：模块 docstring + 全部 `#` 注释（整行 + 行尾）。

    保留 shebang：它是可执行脚本的解释器指令，不是普通注释。
    连续空行压到最多两行（PEP 8 顶格定义之间），避免删注释后留下大段空白。

    为什么用 tokenize 而不是 libcst / ast.unparse：
      - libcst 没有"去注释"的现成 API，自己写 transformer 只能清空注释文本、
        注释行仍留着空行，还要特判 shebang，且要能 parse（约 12ms）；
      - ast.unparse 天然没注释，但它会**整篇重排**（dict 挤成一行、空行结构全变、shebang 丢），
        等于放弃对生成代码版式的控制；
      - tokenize 只按 token 裁文本，不动结构、不要求代码合法（有语法错就原样返回）。
    """
    import io
    import tokenize

    code = _drop_module_docstring(code)

    lines = code.splitlines(keepends=True)
    cut: dict[int, int] = {}          # 行号 -> 注释起始列
    only_comment: set[int] = set()    # 整行都是注释的行号
    try:
        tokens = list(tokenize.generate_tokens(io.StringIO(code).readline))
    except (tokenize.TokenError, IndentationError):
        return code                   # 解析不了就原样返回，别把代码搞坏
    for tok in tokens:
        if tok.type != tokenize.COMMENT:
            continue
        row, col = tok.start
        if row == 1 and lines[0].startswith('#!'):
            continue                  # shebang 留着
        cut[row] = col
        if not lines[row - 1][:col].strip():
            only_comment.add(row)

    out: list[str] = []
    for index, line in enumerate(lines, 1):
        if index in only_comment:
            continue
        if index in cut:
            line = line[:cut[index]].rstrip() + "\n"
        out.append(line)

    # 连续空行最多留两行
    compact: list[str] = []
    blanks = 0
    for line in out:
        if line.strip():
            blanks = 0
            compact.append(line)
            continue
        blanks += 1
        if blanks <= 2:
            compact.append(line)
    return ''.join(compact)



# --------------------------------------------------------------------------- #
# 字面量渲染
# --------------------------------------------------------------------------- #
def _q(value: str) -> str:
    """渲染字符串字面量：**默认单引号**，内容里有单引号时改用双引号。

    不无脑加单引号：XPath / 正则里单引号很常见（`//div[@class='x']`），
    硬套单引号会变成 `'//div[@class=\'x\']'`，难读也难改。
    """
    text = str(value)
    quote = '"' if ("'" in text and '"' not in text) else "'"
    body = (text.replace('\\', '\\\\')
                .replace('\n', '\\n').replace('\r', '\\r').replace('\t', '\\t'))
    if quote == '"':
        body = body.replace('"', '\\"')
    else:
        body = body.replace("'", "\\'")
    return f'{quote}{body}{quote}'


def _lit(value: Any) -> str:
    """把 str / bool / 数字 / list / dict 渲染成单行 Python 字面量。"""
    if isinstance(value, bool):
        return 'True' if value else 'False'
    if isinstance(value, (int, float)):
        return repr(value)
    if value is None:
        return 'None'
    if isinstance(value, str):
        return _q(value)
    if isinstance(value, dict):
        inner = ', '.join(f'{_q(str(k))}: {_lit(v)}' for k, v in value.items())
        return '{' + inner + '}'
    if isinstance(value, (list, tuple)):
        return '[' + ', '.join(_lit(v) for v in value) + ']'
    return _q(str(value))


def re_safe(name: str) -> str:
    cleaned = re.sub(r"\W+", '_', str(name), flags=re.UNICODE).strip('_')
    if not cleaned or cleaned[0].isdigit():
        cleaned = f'f_{cleaned}' if cleaned else 'field'
    return cleaned.lower()


def _url_tail(url: str) -> str:
    """取 URL 里最有辨识度的一段，用作文件名和文档标题。"""
    from urllib.parse import urlsplit

    try:
        split = urlsplit(url if url.startswith('http') else f'http://placeholder{url}')
    except ValueError:
        return 'page'
    if split.path and split.path.strip('/'):
        return split.path.rstrip('/').rsplit('/', 1)[-1] or 'page'
    return split.netloc or 'page'


def _absolute(url: str, cfg: dict[str, Any]) -> str:
    """`/demo` 这种站内相对地址，按服务地址展开成绝对 URL，脚本才能真正跑起来。"""
    if url.startswith('/'):
        base = (cfg.get('base_url') or f'http://{HOST}:{PORT}').rstrip('/')
        return base + url
    return url


def _resolve_url(cfg: dict[str, Any]) -> str:
    return _absolute(str(cfg['url']).strip(), cfg)


def resolve_url(cfg: dict[str, Any]) -> str:
    """对外暴露的「请求地址」：站内相对路径按服务地址展开。"""
    return _resolve_url(cfg)


# --------------------------------------------------------------------------- #
# 配置整理
# --------------------------------------------------------------------------- #
def _infer_kind(expr: str) -> tuple[str, str]:
    """从 XPath 结尾的 `/@xxx` 反推「取属性」，返回 (kind, attr)。

    只在 `kind` **缺省**时用。手写的 `./a[1]/@href` 在运行时本来就是取属性
    （`forge_core.parsers` 只看 expr），但精简 CONFIG 不写 `kind=attr`，
    于是「从代码反推配置」会把它记成 text —— 生成页存的和直接保存的就不一致了。
    显式写了 `kind: text` 的不动：那是用户真配错了，交给校验提示，别偷偷改。
    """
    tail = expr.rstrip('/').rsplit('/', 1)[-1]
    if tail.startswith('@') and len(tail) > 1:
        return 'attr', tail[1:]
    return 'text', ''


def _fields_of(parse: dict[str, Any]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for index, field in enumerate(parse.get('fields') or [], start=1):
        expr = (field.get('expr') or '').strip()
        if not expr:
            continue
        kind = (field.get('kind') or '').strip()
        attr = (field.get('attr') or '').strip()
        if not kind:
            kind, guessed = _infer_kind(expr)
            attr = attr or guessed
        out.append(
            {
                'name': re_safe((field.get('name') or '').strip() or f'field_{index}'),
                'label': (field.get('label') or '').strip(),
                'expr': expr,
                'kind': kind,
                'attr': attr,
                'many': bool(field.get('many')),
            }
        )
    return out


def _field_expr(field: dict[str, Any]) -> str:
    expr = field['expr']
    if field['kind'] == 'attr':
        attr = field.get('attr') or 'href'
        if f'@{attr}' not in expr:
            expr = expr.rstrip('/') + f'/@{attr}'
    return expr


def derive_url_template(base: str, sample: str) -> tuple[str, int] | None:
    """从「第 2 页地址」反推 URL 模板和页码偏移。

    base   = 第 1 页地址，例如 https://site/list/index.html
    sample = 第 2 页地址，例如 https://site/list/index_1.html
    返回 (template, offset)：第 N 页的地址 = template.format(n=N + offset)。
    """
    base = (base or '').strip()
    sample = (sample or '').strip()
    if not sample or sample == base:
        return None

    numbers = list(re.finditer(r"\d+", sample))
    if not numbers:
        return None

    # 优先挑「第 1 页地址里没有的那串数字」——通常就是页码
    for match in reversed(numbers):
        token = match.group()
        if token in base:
            continue
        return sample[: match.start()] + '{n}' + sample[match.end() :], int(token) - 2

    # 都在 base 里：退而求其次，用最后一个数字
    match = numbers[-1]
    return sample[: match.start()] + '{n}' + sample[match.end() :], int(match.group()) - 2


def _page_config(cfg: dict[str, Any], mode: str) -> tuple[dict[str, Any] | None, str | None]:
    """整理 CONFIG["page"]，返回 (配置块, 告警)。mode=none 时不翻页。"""
    page = cfg.get('page') or {}
    if mode == 'none' or not page.get('enabled'):
        return None, None

    start = int(page.get('start') or 1)
    end = int(page.get('end') or start)
    step = int(page.get('step') or 1)
    if end < start:
        end = start
    if step <= 0:
        step = 1

    kind = str(page.get('mode') or 'params').lower()
    if kind not in ('url', 'params', 'data', 'offset'):
        return None, f'未识别的翻页方式 {kind!r}，已关闭翻页。'
    if end == start:
        return None, '翻页的结束页码等于起始页，只会抓一页，已关闭翻页。'

    block: dict[str, Any] = {'enabled': True, 'mode': kind, 'start': start, 'end': end, 'step': step}
    if kind == 'offset':
        where = str(page.get('where') or 'params').lower()
        if where not in ('params', 'data'):
            where = 'params'
        if where == 'data' and str(cfg['method']).upper() in ('GET', 'HEAD'):
            return None, '偏移量要写进请求体，但 GET / HEAD 不发请求体；已关闭翻页。'
        if where == 'data' and isinstance(cfg.get('data'), str):
            return None, 'data 是原始字符串，写不进偏移量；已关闭翻页。'
        block['where'] = where
        block['offset_key'] = (page.get('offset_key') or 'offset').strip() or 'offset'
        block['count_key'] = (page.get('count_key') or 'count').strip() or 'count'
        try:
            block['count'] = max(1, int(page.get('count') or 20))
        except (TypeError, ValueError):
            block['count'] = 20
        return block, None
    if kind in ('params', 'data'):
        block['key'] = (page.get('key') or 'page').strip() or 'page'
        if kind == 'data' and isinstance(cfg.get('data'), str):
            return None, 'data 是原始字符串，无法按字段翻页，已关闭翻页。'
        return block, None

    template = str(page.get('url_template') or '').strip()
    if template:
        # 内核形状（库里的 config_json）自带模板，不必再从「第 2 页地址」反推
        block['url_template'] = template
        block['offset'] = int(page.get('offset') or 0)
        return block, None
    derived = derive_url_template(str(cfg['url']), str(page.get('sample') or ''))
    if derived is None:
        return None, 'URL 翻页需要填「第 2 页地址」，且要和请求地址不同；已关闭翻页。'
    block['url_template'], block['offset'] = derived
    return block, None


def _data_config(cfg: dict[str, Any]) -> Any:
    """请求体：dict 走 json= / data=，str 原样发送；GET / HEAD 一律不带。"""
    if str(cfg['method']).upper() in ('GET', 'HEAD'):
        return {}
    data = cfg.get('data')
    if isinstance(data, str):
        return data
    return data or {}


# --------------------------------------------------------------------------- #
# 片段：文档 / imports / CONFIG / main
# --------------------------------------------------------------------------- #
def _page_doc_line(page_block: dict[str, Any] | None) -> list[str]:
    if not page_block:
        return []
    scope = f"{page_block['start']}→{page_block['end']}"
    if page_block['mode'] == 'url':
        return [f"翻页方式: URL 模板（{scope}）· 第 2 页起 {page_block['url_template']}"]
    if page_block['mode'] == 'offset':
        where = '请求体' if page_block.get('where') == 'data' else '查询参数'
        return [
            f"翻页方式: offset / count（{scope}，每页 {page_block['count']} 条，写在{where}里）"
        ]
    return [f"翻页方式: {page_block['mode']} 字段 {page_block.get('key')}（{scope}）"]


def _build_doc(
    cfg: dict[str, Any],
    lib: str,
    mode: str,
    async_mode: bool,
    item_xpath: str,
    page_block: dict[str, Any] | None = None,
    kind: str = 'list',
) -> list[str]:
    tail = _url_tail(str(cfg['url']))
    fetch_desc = f"{ENGINE_LABELS[lib]}（{'异步' if async_mode else '同步'}）"
    scope_line = (
        '抓取范围: 单个详情页（命令行可以传多个地址，逗号/空格分隔）'
        if kind == 'detail'
        else None
    )
    lines = [
        '#!/usr/bin/env python3',
        '# -*- coding: utf-8 -*-',
        f'"""{tail} · 数据采集与解析脚本',
        '',
        f'目标地址: {_resolve_url(cfg)}',
        f'采集引擎: {fetch_desc}',
        f'解析方式: {MODE_LABEL[mode]}' + (f'（容器 {item_xpath}）' if item_xpath else ''),
        *([scope_line] if scope_line else []),
        *_page_doc_line(page_block),
        f"生成时间: {_dt.datetime.now().strftime('%Y-%m-%d %H:%M:%S')}",
        '',
        '结构：CONFIG（唯一配置）→ 内核（采集 / 解析）→ main',
        '内核：forge_core（脚本同目录、或 PYTHONPATH 指到它所在目录）',
        '',
        '由 SpiderForge 代码生成器产出。请遵守目标站点的 robots.txt 与服务条款，',
        '控制请求频率，避免对第三方站点造成压力。',
        '"""',
    ]
    return lines


def _build_imports(
    mode: str,
    async_mode: bool,
    need_json: bool = False,
    kind: str = 'list',
) -> list[str]:
    """导入区：stdlib + 内核 import，末尾一行 `MARK_IMPORT` 给 hook 当锚点。

    不再输出 `from __future__ import annotations`：项目跑 Python 3.13+，
    `dict[str, Any]` 和 `X | None` 本来就合法，那行没有实际作用，留着只是占位。
    `MARK_IMPORT` 出生就是为了替它当锚点 —— 显式标记，比"借一行本来就有的 import"稳。
    """
    stdlib: list[str] = []
    if async_mode:
        stdlib.append('import asyncio')
    if need_json:  # 只有「采集预览」那种信封才需要 json，正式脚本只打印文本
        stdlib.append('import json')
    stdlib.append('from typing import Any')

    use_detail_helper = kind == 'detail' and mode != 'none'
    names = ['build_async_fetcher' if async_mode else 'build_fetcher']
    if mode != 'none' and not use_detail_helper:
        names.append('build_parser')
        # 详情脚本一个地址一条记录：既不翻页也不用 brief_line，别 import 进来占地方
        if kind != 'detail':
            names += ['page_configs', 'brief_line']
    if not use_detail_helper:
        names.append('is_error')

    lines = [*stdlib, '', f'from forge_core import {", ".join(sorted(names))}']
    if not need_json:      # 预览脚本不进 hook 流程，不用留锚点
        lines.append('from validators import normalize_row')
        if use_detail_helper:
            lines.append('from cs_utils.detail_tools import parse_detail')
        if kind == 'detail':
            # 详情要拿当前数据行的列表页 host 做跨主域检查（写进 CONFIG['_list_domain']）
            lines.append('from platform_api import detail_list_domain')
        lines += ['', MARK_IMPORT]
    return lines


def _build_config(
    cfg: dict[str, Any],
    lib: str,
    mode: str,
    fields: list[dict[str, Any]],
    item_xpath: str,
    abs_url: bool,
    page_block: dict[str, Any] | None = None,
    full: bool = False,
) -> list[str]:
    """渲染 `CONFIG` 字面量。

    **默认只写「偏离默认值」的键**：CONFIG 里没给的，运行期由
    `forge_core.normalize_config()` 用 `DEFAULTS` 兜底，行为完全一致，
    但脚本能从 23 行降到 8~9 行、一眼能看出"这个站特殊在哪"。

    `full=True` 时把默认值也写出来 —— 给"拷给别人跑、需要看到全部可调项"的场景。

    判断口径只有一处：`forge_core.DEFAULTS` / `PAGE_DEFAULTS` / `PARSE_DEFAULTS`。
    生成器不再自己写字面量默认值，否则内核改默认、生成器不跟着改就会漂。
    """
    parse: dict[str, Any] = {}
    if mode != PARSE_DEFAULTS['mode'] or full:
        parse['mode'] = mode
    if mode == 'lxml':
        if item_xpath:
            parse['item_xpath'] = item_xpath
        if not abs_url:
            parse['abs_url'] = False
    elif mode == 'json':
        root = (cfg['parse'].get('json_root') or '').strip()
        if root:
            parse['json_root'] = root

    omitted: list[str] = []
    target = _resolve_url(cfg)
    method = str(cfg['method']).upper()

    # 只写「真正发起请求的地址」：浏览器能打开的地址是点选/预览用的，
    # 属于平台侧概念，不进脚本（使用者要拼别的地址自己加）。
    entries: list[tuple[str, str, str]] = [('url', _q(target), '# 真正发起请求的地址')]

    if full or method != 'GET':
        entries.append(('method', _q(method), ''))
    else:
        omitted.append('method')

    if full or lib != DEFAULTS['engine']:
        entries.append(('engine', _q(lib), '# requests / curl_cffi / httpx / pwr_render'))
    else:
        omitted.append('engine')

    impress = cfg['fetch'].get('impersonate') or 'chrome'
    if lib == 'curl_cffi' and (full or impress != 'chrome'):
        entries.append(('impersonate', _q(impress), '# 浏览器指纹'))

    if lib == 'pwr_render':
        fetch_cfg = cfg.get('fetch') or {}
        render_mode = int(fetch_cfg.get('render_mode', DEFAULTS['render_mode']))
        if full or render_mode != DEFAULTS['render_mode']:
            entries.append(('render_mode', str(render_mode),
                            '# 0 pure / 1 stealth / 2 customize / 3 undetected'))
        else:
            omitted.append('render_mode')
        raw_pwr_url = fetch_cfg.get('pwr_url') or DEFAULTS['pwr_url']
        if isinstance(raw_pwr_url, (list, tuple)):
            pwr_urls = [str(item).strip() for item in raw_pwr_url if str(item).strip()]
            pwr_urls = pwr_urls or [DEFAULTS['pwr_url']]
            entries.append(('pwr_url', repr(pwr_urls),
                            '# browser_pwr_api 渲染地址列表（每次渲染随机选一个）'))
        else:
            pwr_url = str(raw_pwr_url).strip()
            if full or pwr_url != DEFAULTS['pwr_url']:
                entries.append(('pwr_url', _q(pwr_url), '# browser_pwr_api 渲染地址（POST /renderer）'))
            else:
                omitted.append('pwr_url')
        pwr_code = str(fetch_cfg.get('pwr_code') or '')
        if full or pwr_code:
            entries.append(('pwr_code', _lit(pwr_code),
                            '# 自定义 Playwright 代码（空则默认 goto+networkidle+取整页 HTML）'))
        else:
            omitted.append('pwr_code')

    if full or bool(cfg.get('fake_useragent')):
        entries.append(('fake_useragent', _lit(bool(cfg.get('fake_useragent'))),
                        '# True 则随机 UA（覆盖 headers 里的 User-Agent，需 fake-useragent）'))
    else:
        omitted.append('fake_useragent')

    if full or bool(cfg.get('accept_different_domain')):
        entries.append(('accept_different_domain', _lit(bool(cfg.get('accept_different_domain'))),
                        '# 详情允许跨主域链接（默认 False：与列表页主域不同直接返回 DomainError、不发请求）'))
    else:
        omitted.append('accept_different_domain')

    for key, comment in (('headers', '# 留空则用内核默认头（含浏览器 UA / Accept-Language）'),
                         ('params', ''),
                         ('cookies', "# Cookie 会拼成请求头，也可以直接写 headers['Cookie']"),
                         ('data', '# 请求体：dict → json= / data=；str → 原样发送')):
        value = _data_config(cfg) if key == 'data' else cfg[key]
        if full or value:
            entries.append((key, _lit(value), comment))
        else:
            omitted.append(key)

    if full or not bool(cfg.get('data_as_json', True)):
        entries.append(('data_as_json', _lit(bool(cfg.get('data_as_json', True))),
                        '# True → json=data，False → data=data'))
    else:
        omitted.append('data_as_json')

    # 只写偏离默认的运行参数。外部要及时改 `delay` 不必依赖这里 ——
    # 用 `stmt` hook 在 CONFIG 后面 `CONFIG.update({"delay": ...})` 就能补，
    # 所以它和 timeout / retries 一样，等于默认值就不写。
    for key, comment in (('timeout', ''), ('verify_ssl', ''),
                         ('retries', '# 失败重试次数'),
                         ('delay', '# 每页之间等待的秒数')):
        value = cfg[key]
        if full or value != DEFAULTS[key]:
            entries.append((key, _lit(value), comment))
        else:
            omitted.append(key)

    if parse:
        entries.append(('parse', _lit(parse), ''))
    else:
        omitted.append('parse')

    page_entries: list[tuple[str, str, str]] = []
    if page_block:
        pb = page_block
        page_entries.append(('enabled', 'True', ''))
        if full or pb['mode'] != PAGE_DEFAULTS['mode']:
            page_entries.append(('mode', _q(pb['mode']), '# url / params / data / offset'))
        else:
            omitted.append('page.mode')
        # end 必须写：它没有默认值，省了就等于「只抓一页」
        for key in ('start', 'end', 'step'):
            value = pb[key]
            # `end` 无条件写：外部批量程序要用 value hook 改页数，键必须存在
            if full or key == 'end' or value != PAGE_DEFAULTS[key]:
                page_entries.append((key, str(value), '# 外部批量程序改页数用（value hook 直接改它）' if key == 'end' else ''))
            else:
                omitted.append(f'page.{key}')
        if pb['mode'] in ('params', 'data'):
            if full or pb['key'] != PAGE_DEFAULTS['key']:
                page_entries.append(('key', _q(pb['key']), ''))
            else:
                omitted.append('page.key')
        elif pb['mode'] == 'offset':
            for key, comment in (('where', '# params / data'),
                                 ('offset_key', ''), ('count_key', '')):
                if full or pb[key] != PAGE_DEFAULTS[key]:
                    page_entries.append((key, _q(pb[key]), comment))
                else:
                    omitted.append(f'page.{key}')
            if full or pb['count'] != PAGE_DEFAULTS['count']:
                page_entries.append(('count', str(pb['count']), '# 每页条数'))
            else:
                omitted.append('page.count')
        else:  # url 模板
            page_entries.append(('url_template', _q(pb['url_template']), '# 第 2 页起用'))
            if full or pb['offset']:
                page_entries.append(('offset', str(pb['offset']), '# n = 页码 + offset'))
            else:
                omitted.append('page.offset')

    lines = [SEP, '# 配置：整份脚本只依赖这一个对象（采集 + 解析都从这里取参数）']
    if omitted and not full:
        head = '、'.join(omitted[:6])
        more = f' 等 {len(omitted)} 项' if len(omitted) > 6 else ''
        lines.append(f'# 未写出的字段取内核默认：{head}{more}'
                     f'（默认值见 forge_core/config.py 的 DEFAULTS）')
    lines += [SEP, 'CONFIG: dict[str, Any] = {']

    for key, value, comment in entries:
        tail = f'  {comment}' if comment else ''
        lines.append(f'{INDENT}{_q(key)}: {value},{tail}')

    if page_block:
        page_key = _q('page')
        lines.append(f'{INDENT}{page_key}: {{')
        for key, value, comment in page_entries:
            tail = f'  {comment}' if comment else ''
            lines.append(f'{INDENT * 2}{_q(key)}: {value},{tail}')
        lines.append(f'{INDENT}}},')

    if mode != 'none':
        fields_key = _q('fields')
        lines.append(f'{INDENT}{fields_key}: [')
        for field in fields:
            # 只写「偏离默认」的项：name + expr 必须，其余能省就省（运行时取值只看 expr）。
            #   kind=html → 要 innerHTML，必须写；many=True → 要全部命中，必须写
            #   kind=text / kind=attr / attr / many=False 都不写 ——
            #   注意 kind=attr 的信息没丢，它由 expr 结尾的 `/@xxx` 表达，
            #   反推时 `_infer_kind` 会还原（运行只看 expr，不看 kind）
            spec = {'name': field['name'], 'expr': _field_expr(field)}
            if full:
                # 全量：把取值方式的四个键都摊开，拷走后一眼能改
                spec['kind'] = field['kind']
                if field['kind'] == 'attr':
                    spec['attr'] = field.get('attr') or 'href'
                spec['many'] = bool(field['many'])
            else:
                # 精简：只写非默认的（kind=text / many=False 都是默认行为）
                if field['kind'] == 'html':
                    spec['kind'] = 'html'
                if field['many']:
                    spec['many'] = True
            lines.append(f"{INDENT * 2}# {field.get('label') or field['name']}")
            lines.append(f'{INDENT * 2}{_lit(spec)},')
        lines.append(f'{INDENT}],')

    lines.append('}')
    return lines


def _build_before_save(comments: bool, kind: str = 'list') -> list[str]:
    """产出入库前的默认 hook：`before_save(row) -> row | None`。

    默认调用 `validators.normalize_row(row, kind=…)`：把约定字段归一、补默认值，
    和入库 `prepare()` 用同一份规则（脚本侧测试输出 == 入库数据，2026-12-15）。
    这个站要清洗字段、过滤广告行，就把调用改成自己的逻辑（结尾记得
    `return normalize_row(row, kind=…)`，否则缺的字段入库时才兜底）。

    `comments=False` 时连 docstring 也不给（它也是"说明性内容"），只留两行代码。
    """
    lines = [
        SEP,
        '# 入库前处理：默认补齐约定字段的默认值 / 归一（列表 title/date/url，详情只碰 content）。',
        '# 要清洗 / 过滤就改这里；返回 None 表示这条不入库。',
        '# 记录形状是 {fields: {...}, config: {...}}：字段都在 row["fields"] 里，别直接 row["title"]。',
        SEP,
        'def before_save(row: dict[str, Any]) -> dict[str, Any] | None:',
    ]
    if comments:
        lines += [
            f'{INDENT}"""入库前处理一条记录。',
            '',
            f'{INDENT}默认调用 normalize_row：补默认值 + 归一（和入库校验同一套规则）。',
            f'{INDENT}自定义时原地改 row["fields"] 后记得 return normalize_row(row, kind={kind!r})。',
            f'{INDENT}返回 None（或任何假值）→ 这条不入库；返回 row → 照常入库。',
            f'{INDENT}注意：改 row["fields"]["url"] 会改变去重用的 _id（同一页面可能变成两条），慎用。',
            f'{INDENT}"""',
        ]
    lines += [f'{INDENT}return normalize_row(row, kind={kind!r})']
    return lines


def _build_main(mode: str, async_mode: bool, emit: str = 'script', kind: str = 'list') -> list[str]:
    """主流程：`run()` + 两处锚点（MARK_IMPORT 在导入区、MARK_SAVE 在保存点）。

    模板对齐祥哥的 demo：入口叫 `run`、变量一行解包（`cost, page, api`）、
    每页一行 `'*' * 23` 分隔的摘要、结尾 `all done ✔`。
    """
    aw = 'await ' if async_mode else ''
    a = 'async ' if async_mode else ''
    factory = 'build_async_fetcher' if async_mode else 'build_fetcher'
    # 请求完立刻释放连接：httpx 的 Client/AsyncClient 要显式 close，否则每页漏一个连接池
    close_line = 'await fetcher.aclose()' if async_mode else 'fetcher.close()'

    if emit == 'collect':
        # 预览用：只采集不解析，把正文塞进 JSON 信封交给后端（不进 hook 流程）
        return [
            SEP,
            '# 采集预览：只发请求、不解析，正文以 JSON 信封打印',
            SEP,
            f'{a}def main() -> dict[str, Any]:',
            f'{INDENT}"""跑一次采集，返回 {{ok, error, content, bytes}}。"""',
            f'{INDENT}fetcher = {factory}(CONFIG)',
            f'{INDENT}content = {aw}fetcher()',
            f'{INDENT}{close_line}',
            f'{INDENT}if is_error(content):',
            f'{INDENT * 2}return {{"ok": False, "error": content, "content": "", "bytes": 0}}',
            # 在子进程里就按字节截断：父进程不必先收下整页再丢掉（否则内存是页面大小的 3 倍）
            f'{INDENT}content = content.encode("utf-8")[:{MAX_PREVIEW_BYTES}]'
            f'.decode("utf-8", "ignore")',
            f'{INDENT}return {{"ok": True, "error": None, "content": content, "bytes": len(content.encode("utf-8"))}}',
            '',
            '',
            'if __name__ == \'__main__\':',
            # 异步版 main() 是协程，必须交给 asyncio.run 跑
            f'{INDENT}print(json.dumps({"asyncio.run(main())" if async_mode else "main()"}, ensure_ascii=False))',
            '',
        ]

    if kind == 'detail' and mode != 'none':
        # 详情页：一个地址一条记录，地址来自 CONFIG['url']（实时详情 hook 改的就是它）
        body = [
            # 当前数据行的列表页 host（无 PLATFORM_DATA_ID 时是 ''，fetcher 就不拦跨主域）
            f"{INDENT}CONFIG['_list_domain'] = detail_list_domain()",
            f'{INDENT}fetcher = {factory}(CONFIG)',
            f'{INDENT}content = {aw}fetcher()',
            f'{INDENT}cost = round(fetcher.last_elapsed, 3)',
            f'{INDENT}{close_line}',
            '',
            # 解析兜底 + content 状态判定统一在 cs_utils.detail_tools.parse_detail 里
            f'{INDENT}row, detail_status = parse_detail(CONFIG, content)',
            '',
            f"{INDENT}print('*' * 23, f'cost: {{cost}}s  detail_status: {{detail_status}}', '*' * 23)",
            '',
            f'{INDENT}{MARK_SAVE}',
            '',
            f'{INDENT}from pprint import pprint',
            f'{INDENT}row = before_save(row)',
            f"{INDENT}if row.get('_filled'):",
            f"{INDENT * 2}print(f'{{\"、\".join(row.get('_filled') or [])}} 字段不合格，已填默认值')",
            f"{INDENT}pprint({{k: (v[:777] + '...') if isinstance(v, str) and len(v) > 777 else v for k, v in row['fields'].items()}})",
        ]
        head = [
            SEP,
            '# 主流程：抓详情页 → 整页解析成一条记录 → 打印',
            SEP,
            f'{a}def run() -> None:',
        ]
    elif mode == 'none':
        body = [
            f'{INDENT}fetcher = {factory}(CONFIG)',
            f'{INDENT}content = {aw}fetcher()',
            f"{INDENT}cost, api = round(fetcher.last_elapsed, 3), CONFIG['url']",
            f'{INDENT}{close_line}',
            '',
            f'{INDENT}if is_error(content):',
            f"{INDENT * 2}print('*' * 23, f'cost: {{cost}}s failed! error_with: {{content}}', '*' * 23)",
            f'{INDENT * 2}return',
            '',
            f"{INDENT}print('*' * 23, f'chars: {{len(content)}} cost: {{cost}}s api: {{api}}', '*' * 23)",
            f'{INDENT}print(content[:800])',
        ]
        head = [
            SEP,
            '# 主流程：采集 → 输出（没配解析，直接把正文打出来）',
            SEP,
            f'{a}def run() -> None:',
        ]
    else:
        body = [
            f'{INDENT}for config in page_configs(CONFIG):',
            f'{INDENT * 2}fetcher = {factory}(config)',
            f'{INDENT * 2}content = {aw}fetcher()',
            f"{INDENT * 2}cost, page, api = round(fetcher.last_elapsed, 3), config['_page'], config['_target']",
            f'{INDENT * 2}{close_line}',
            '',
            f'{INDENT * 2}if is_error(content):',
            f"{INDENT * 3}print('*' * 23, f'page: {{page}} cost: {{cost}}s failed! error_with: {{content}}', '*' * 23)",
            f'{INDENT * 3}break',
            '',
            f'{INDENT * 2}page_rows = list(build_parser(config)(content))',
            f"{INDENT * 2}print('*' * 23, f'page: {{page}} cost: {{cost}}s data_count: {{len(page_rows)}} api: {{api}}', '*' * 23)",
            f'{INDENT * 2}if not page_rows:',
            f'{INDENT * 3}break',
            '',
            f'{INDENT * 2}{MARK_SAVE}',
            '',
            f'{INDENT * 2}for index, row in enumerate(page_rows, 1):',
            f"{INDENT * 3}row = before_save(row)",
            f"{INDENT * 3}filled = row.get('_filled') or []",
            f"{INDENT * 3}print(f'  {{index:>3}}. {{brief_line(row[\"fields\"])}}' + (f'  ← {{\"、\".join(filled)}} 已填默认值' if filled else ''))",
            '',
            f"{INDENT}print('all done ✔')",
        ]
        head = [
            SEP,
            "# 主流程：逐页采集 → 解析 → 打印（page_configs 按 CONFIG['page'] 翻页）",
            '# 每页一行摘要（第几页 · 几条 · 这次请求的网络耗时 · 实际打到哪）；',
            '# 不把整轮数据攒在内存里，页面抓完就丢，输出是流式的。',
            SEP,
            f'{a}def run() -> None:',
        ]
    tail = (
        ['', '', 'if __name__ == \'__main__\':', f'{INDENT}asyncio.run(run())', '']
        if async_mode
        else ['', '', 'if __name__ == \'__main__\':', f'{INDENT}run()', '']
    )
    return [*head, *body, *tail]


# --------------------------------------------------------------------------- #
# 对外入口
# --------------------------------------------------------------------------- #
def generate(cfg: dict[str, Any], emit: str = 'script', kind: str = 'list',
             full: bool = False, comments: bool = False) -> dict[str, Any]:
    """返回 {"code": str, "warnings": list[str], "filename": str}。

    kind="list" 是列表页（可能翻页），kind="detail" 是详情页（一个地址一条记录、
    不锚定容器、字段用整页 XPath，main 可以接命令行传入的多个地址）。

    cfg 里给了 url / method / headers / data / fetch / parse 就能跑；
    timeout、verify、retries、delay 缺省时用 settings.DEFAULTS。

    emit="collect" 时生成「只采集不解析」的预览脚本：CONFIG 与正式脚本完全一致，
    只是 main() 把正文塞进 JSON 信封打印出来，供后端执行后取回。

    full=False（默认）时 CONFIG 只写偏离默认值的键，运行期由 `normalize_config()` 兜底；
    full=True 时把默认值全写出来（给"拷走自己跑、要看到全部可调项"的场景）。

    comments=False（默认）时把生成的注释全部去掉（`strip_comments`），代码更短；
    True 时保留每行配置的说明 —— 前端「保留注释」勾选框控制的就是它。
    """
    cfg = dict(cfg or {})
    warnings: list[str] = []
    cfg.setdefault('url', '')          # 没填 url 也别 KeyError，交给下面的告警说人话
    cfg.setdefault('method', 'GET')
    cfg.setdefault('headers', {})
    cfg.setdefault('params', {})
    cfg.setdefault('cookies', {})
    cfg.setdefault('data', {})
    cfg.setdefault('data_as_json', True)
    cfg.setdefault('fetch', {})
    # 不能在这里补 `{'mode': 'none'}`：CONFIG 里 parse 常被整块省略（等于默认 lxml），
    # 补成 none 之后下面的 setdefault 就补不回 lxml 了，字段会被整个丢掉
    # （详情代码的 CONFIG 就是这样：只有 url + fields，没有 parse）。
    cfg.setdefault('parse', {})
    # 只补"整块缺失"不够：`{'parse': {'item_xpath': …}}` 这种只写了半个块的配置，
    # 下面 `cfg['parse']['mode']` 会 KeyError。子键也补上默认值。
    if not isinstance(cfg['fetch'], dict):
        cfg['fetch'] = {}
    # 兼容「内核形状」的输入：库里 config_json 存的就是 CONFIG 那份，
    # 它用顶层的 `engine` / `impersonate`，没有 `fetch` 这一层。
    # 不接这个口，拿 config_json 重新生成会静默掉回 requests。
    if not cfg['fetch'].get('lib'):
        cfg['fetch']['lib'] = cfg.get('engine') or 'requests'
    if cfg.get('impersonate') and not cfg['fetch'].get('impersonate'):
        cfg['fetch']['impersonate'] = cfg['impersonate']
    # 内核形状的 pwr_render 配置也在顶层（render_mode / pwr_url / pwr_code），一起接上
    for key in ('render_mode', 'pwr_url', 'pwr_code'):
        if cfg['fetch'].get(key) in (None, '') and cfg.get(key) not in (None, ''):
            cfg['fetch'][key] = cfg[key]
    if not isinstance(cfg['parse'], dict):
        cfg['parse'] = {'mode': 'none'}
    # 兼容「内核形状」：CONFIG 把 `fields` 放在顶层，表单把它放在 `parse.fields`
    if not cfg['parse'].get('fields') and isinstance(cfg.get('fields'), list):
        cfg['parse']['fields'] = cfg['fields']
    # mode 缺省时按「有没有字段」推断：有字段就是 XPath 解析，一个都没有才是「仅采集」。
    # 显式写了 mode（包括显式写 'none'）的都尊重。
    if not cfg['parse'].get('mode'):
        cfg['parse']['mode'] = 'lxml' if cfg['parse'].get('fields') else 'none'
    cfg['parse'].setdefault('abs_url', True)
    for key, value in DEFAULTS.items():
        # 不能只用 setdefault：显式传 `None`（例如 `{'timeout': None}`）时 setdefault 不会替换，
        # 于是 CONFIG 里写出 `None`，运行期 `bool(None)` 会把 verify_ssl 变成 False（SSL 校验被关掉）、
        # retries 变 0。这里把 None 一律当作"没给"，回落到默认值。
        if cfg.get(key) is None:
            cfg[key] = value
    # 页面接口用 verify，脚本里叫 verify_ssl，两个名字都收
    if 'verify' not in cfg:
        cfg['verify'] = bool(cfg.get('verify_ssl', DEFAULTS['verify_ssl']))

    # pwr_render 的配置在 fetch 分组里；缺省时从 DEFAULTS 补齐，后面生成 CONFIG 时统一取
    fetch_cfg = cfg['fetch']
    if fetch_cfg.get('render_mode') is None:
        fetch_cfg['render_mode'] = DEFAULTS['render_mode']
    if not str(fetch_cfg.get('pwr_url') or '').strip():
        fetch_cfg['pwr_url'] = DEFAULTS['pwr_url']
    if fetch_cfg.get('pwr_code') is None:
        fetch_cfg['pwr_code'] = ''

    lib = cfg['fetch']['lib']
    async_mode = bool(cfg['fetch'].get('async_mode'))
    collect = emit == 'collect'
    mode = 'none' if collect else cfg['parse']['mode']

    if lib not in ENGINE_LABELS:
        lib = 'requests'
        warnings.append('未识别的采集库，已回退到 requests。')
    if mode not in MODE_LABEL:
        mode = 'lxml'
        warnings.append('未识别的解析方式，已回退到 lxml。')
    if lib == 'requests' and async_mode:
        warnings.append('requests 没有原生异步，已用 asyncio.to_thread 包一层线程池。')
    if lib == 'pwr_render':
        if async_mode:
            async_mode = False
            cfg['fetch']['async_mode'] = False
            warnings.append('pwr_render 只支持同步执行，已按同步生成。')
        try:
            render_mode = int(cfg['fetch'].get('render_mode') or 0)
        except (TypeError, ValueError):
            render_mode = -1
        if render_mode not in (0, 1, 2, 3):
            warnings.append(f'render_mode 只能是 0/1/2/3，收到 {render_mode!r}，已回退 0。')
            render_mode = 0
        cfg['fetch']['render_mode'] = render_mode
        if str(cfg['method']).upper() not in ('GET', 'HEAD') or cfg.get('data'):
            warnings.append('pwr_render 默认渲染代码只按 GET 打开页面；'
                            'POST / 请求体请在 pwr_code 里自行实现。')
    if not str(cfg['url']).lower().startswith(('http://', 'https://')) and not str(cfg['url']).startswith('/'):
        warnings.append('URL 不是 http/https 开头，脚本可能跑不起来。')
    if not cfg['verify']:
        warnings.append('已关闭 SSL 校验（verify_ssl=False），仅建议调试时使用。')
    if str(cfg['method']).upper() in ('GET', 'HEAD') and cfg.get('data'):
        cfg['data'] = {}
        warnings.append('GET / HEAD 不带请求体，已忽略 data。')
    if isinstance(cfg.get('data'), str) and not cfg['data'].strip():
        cfg['data'] = {}
    if isinstance(cfg.get('data'), str) and cfg['data'] and not cfg.get('data_as_json', True):
        warnings.append('data 是字符串，data_as_json 不生效（原样发送）。')
    if cfg.get('fake_useragent') and any(k.lower() == 'user-agent' for k in cfg['headers']):
        warnings.append("已启用 fake-useragent，CONFIG['headers'] 里的 User-Agent 会被忽略。")

    # 详情页不翻页、也不锚定容器：整页就是一条记录
    page_block, page_warning = (None, None) if kind == 'detail' else _page_config(cfg, mode)
    if page_warning:
        warnings.append(page_warning)

    fields = _fields_of(cfg['parse'])
    # 填了字段名、XPath 空着：_fields_of 会静默丢掉，用户只会觉得「少了个字段」
    for raw in cfg['parse'].get('fields') or []:
        if (raw.get('name') or '').strip() and not (raw.get('expr') or '').strip():
            warnings.append(f'字段 {str(raw.get("name")).strip()} 还没填 XPath，已跳过。')
    item_xpath = '' if kind == 'detail' else (cfg['parse'].get('item_xpath') or '').strip()
    abs_url = bool(cfg['parse'].get('abs_url', True)) and mode == 'lxml'
    if mode != 'none' and not fields:
        warnings.append('还没有配置解析字段，生成的脚本只会输出空记录。')
    if kind == 'list' and mode == 'lxml' and not item_xpath:
        warnings.append('还没锚定数据容器，脚本会把整页当成一条记录。')
    if kind == 'list' and mode == 'lxml' and item_xpath and not fields:
        warnings.append('已锚定容器但还没有字段，解析结果里只有容器 HTML。')

    # 字段取值方式写反的两种常见情况（用户踩过：标题变成链接）
    for field in fields:
        expr = field['expr'].rstrip('/')
        last = expr.rsplit('/', 1)[-1].strip() if '/' in expr else ''
        if field['kind'] == 'text' and last.lower() in ATTR_LIKE:
            warnings.append(
                f'字段 {field["name"]} 选的是「取文本」，XPath 却以 /{last} 结尾 —— '
                f'{last} 是属性、不是子元素，多半取不到值；'
                f'想取这个属性请把类型改成「取属性」，属性名填 {last}')
        elif field['kind'] == 'attr' and field['attr'] and last == field['attr']:
            warnings.append(
                f'字段 {field["name"]} 的 XPath 结尾多了 /{last}：'
                f'属性名由「属性名」那一格决定，这里只写元素路径（如 .//a[1]）')

    tail = _url_tail(str(cfg['url']))
    name = re_safe(tail.split('.')[0]) or 'page'
    if kind == 'detail' and name.startswith('f_'):  # /story/1024 这种纯数字结尾：1024_detail.py
        name = name[2:]

    code = [
        *_build_doc(cfg, lib, mode, async_mode, item_xpath, page_block, kind),
        '',
        *_build_imports(mode, async_mode, need_json=collect, kind=kind),
        '',
        *_build_config(cfg, lib, mode, fields, item_xpath, abs_url, page_block, full),
    ]
    if emit == 'script':                 # 预览脚本不落库，不需要这个 hook
        code += ['', '', *_build_before_save(comments, kind)]
    code += ['', '', *_build_main(mode, async_mode, emit, kind), '']

    suffix = '_detail' if kind == 'detail' else '_spider'
    text = "\n".join(code)
    if not comments:
        text = strip_comments(text)
    return {
        'code': text,
        'warnings': warnings,
        'filename': f'{name}{suffix}.py',
    }
