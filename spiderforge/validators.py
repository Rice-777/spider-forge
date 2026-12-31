# -*- coding: utf-8 -*-
# -------------------------------------------------
# File:          validators.py
# IDE:           PyCharm
# Description:   入库前的字段校验与清洗（子进程里用，不依赖 pydantic）
# Author:        Rice
# date:          2026/11/16
# -------------------------------------------------
"""入库前的字段校验与清洗。

和「政策项目」那种强类型 schema 的区别：那边数据合格率必须 100%，不合格就停；
我们是通用采集器，**目标是不让一条脏数据毁掉整轮采集**，所以这里的原则是

    能修的就修（补协议、转字符串），修不了的跳过，并且说清楚为什么。

重点挡三类会让入库直接失败的输入（都是实际会踩的）：

1. `bytes` —— `json.dumps` 直接抛 `TypeError`，一条脏数据就能让整页入库失败；
2. `NaN` / `Infinity` —— 序列化出来是 `NaN`，不是合法 JSON，ES 拒收；
3. 不是绝对地址的 `url` —— 能入库，但 `_id` 会基于它去重，之后详情跳转/采集全对不上。

**约定字段（2026-12-15 追回最初的分工）**：列表只管 `title` / `url` / `date`，详情只管 `content`。
触发条件有三种，全部按 `config.DEFAULT_*` 兜底：

- 列表：`title` / `url` / `date`；`content` 不兜底、不记 filled；
- 详情：**只有 `content`**；`title` / `date` / `url` 不补默认、不校验格式（配了就原样保留），
  详情 url 只用来校验 / 算 `_id`，不写进 `fields`。

三种触发：

- CONFIG 的 `fields` 里**没配**这个字段；
- 配了但**没命中**（XPath/JSON 取不到）；
- 命中了但**值为空 / 类型不对**（先 `normalize_value` 再判，能转成文本的照用）。

兜底不是静默的：`prepare()` 返回的 `record['filled']` 列出这次填了哪几个字段，
`save_rows` / `save_detail` 汇总成日志行；`strict=True` 时**整页校验完再抛**（见 platform_api）。

**同一套规则在脚本侧也跑一遍**（2026-12-15）：`normalize_row(row, kind)` 是生成脚本里
`before_save()` 的默认实现，给 editor 的测试输出补上同样的默认值/归一。
`prepare()` 在入库时照旧校验与兜底（`before_save` 被改成不调 `normalize_row` 时日志里
仍会出现「字段不合格已填默认值」）。

校验是**纯函数、不碰网络**，所以调用方可以放心地在每页入库前跑一遍。
"""
from __future__ import annotations

import json
import re
from datetime import date, datetime
from typing import Any
from urllib.parse import urljoin

from lxml import html as lxml_html

import config
from cs_utils.date_tools import convert_to_standard_time, date_to_date_ts

# 标题上限（title 会进 keyword 字段，太长既占空间又难精确匹配）
MAX_TITLE = 1000
# 一条记录所有额外字段（payload）的 JSON 体积上限
MAX_PAYLOAD = 512 * 1024
# url 长度上限（浏览器也有类似限制）
MAX_URL = 2048
# 这些不是"能抓的网页"
BAD_SCHEMES = ('javascript:', 'data:', 'mailto:', 'tel:', 'about:', 'file:', 'ftp:')
# 列表行里内嵌详情的约定字段：fields['content_from_list'] = {'content': ..., '其它详情字段': ...}
CONTENT_FROM_LIST = 'content_from_list'


def normalize_value(value: Any) -> Any:
    """把任意值转成能安全写进 JSON 的形态。

    - `NaN` / `Infinity` → `None`（否则序列化出非法 JSON，ES 拒收）
    - `bytes` / `bytearray` → 按 utf-8 解码（否则 `json.dumps` 抛 TypeError）
    - `datetime` / `date` → `YYYY-MM-DD HH:MM:SS`
    - `set` / `tuple` → `list`；`dict` / `list` 递归处理
    - 认不出来的对象 → `str()`
    """
    if value is None or isinstance(value, (bool, int, str)):
        return value
    if isinstance(value, float):
        # NaN 不等于自己，这是最省事的判断
        if value != value or value in (float('inf'), float('-inf')):
            return None
        return value
    if isinstance(value, (bytes, bytearray)):
        return bytes(value).decode('utf-8', 'replace')
    if isinstance(value, datetime):
        return value.strftime('%Y-%m-%d %H:%M:%S')
    if isinstance(value, date):
        return value.strftime('%Y-%m-%d')
    if isinstance(value, dict):
        return {str(k): normalize_value(v) for k, v in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [normalize_value(v) for v in value]
    return str(value)


def check_url(raw: Any) -> tuple[bool, str, str]:
    """校验并规范化链接，返回 `(ok, url, 失败原因)`。

    只做"能不能当采集目标"这件事：必须 http(s) 绝对地址。
    协议相对地址（`//host/path`）按 https 补全——很多站这么写。
    """
    url = str(raw or '').strip()
    if not url:
        return False, '', '缺 url 字段'
    if url.startswith('//'):
        url = 'https:' + url
    if len(url) > MAX_URL:
        return False, '', f'url 太长（{len(url)} 字符，上限 {MAX_URL}）'
    lower = url.lower()
    for scheme in BAD_SCHEMES:
        if lower.startswith(scheme):
            return False, '', f"不是可采集的链接（{scheme.rstrip(':')}）"
    if not lower.startswith(('http://', 'https://')):
        return False, '', '不是绝对地址（应以 http:// 或 https:// 开头）'
    return True, url, ''


def _as_text(value: Any) -> str:
    """任意值 → 字符串：`None` → ''，`dict/list` → JSON 文本，其余走 `normalize_value`。

    不去空白（content 是 HTML，前导空白有语义）；调用方按字段自己 strip。
    """
    if value is None:
        return ''
    if isinstance(value, (dict, list, tuple, set)):
        return json.dumps(normalize_value(value), ensure_ascii=False)
    text = normalize_value(value)
    return '' if text is None else str(text)


# content 里按 detail_url 补全的「标签 → 属性」（2026-12-15；对齐祥哥的 content hook：
# img / video / iframe / source 的 src，a 的 href）。别的标签（link、script…）不碰。
_LINK_TAG_ATTRS: dict[str, tuple[str, ...]] = {
    'img': ('src',), 'video': ('src',), 'iframe': ('src',), 'source': ('src',),
    'a': ('href',),
}
_TAG_ATTR_RE = {
    tag: re.compile(r'(?i)(?<![\w:.-])(%s)(\s*=\s*)(?:"([^"]*)"|\'([^\']*)\'|([^\s"\'=<>`]+))'
                    % '|'.join(attrs))
    for tag, attrs in _LINK_TAG_ATTRS.items()
}
# 开始标签：属性段允许引号里有 `>`（`title="a > b"` 不会被截断）
_OPEN_TAG_RE = re.compile(
    r'<(?P<tag>a|img|video|iframe|source)\b(?P<attrs>(?:[^>"\']|"[^"]*"|\'[^\']*\')*)>',
    re.I | re.S)
# 这些协议/锚点不补（`javascript:` 补成绝对地址也不会是有效链接）
_KEEP_SCHEMES = ('javascript:', 'mailto:', 'tel:', 'data:', 'blob:', 'about:')


def _absolute_link(base: str, raw: str) -> str:
    """把 content 里的一个链接按 `base`（详情页 URL）补成绝对地址；不该动的原样返回。"""
    value = (raw or '').strip()
    if not value or value.startswith('#'):
        return raw
    if value.lower().startswith(_KEEP_SCHEMES):
        return raw
    try:
        joined = urljoin(base, value)
    except ValueError:
        return raw
    return raw if joined == value else joined       # 已是绝对地址 → 原样不动（幂等）


def _absolutize_content(html: str, base_url: str) -> str:
    """正则版补相对链接：**lxml 解析失败时的兜底**（只改属性值，不改 HTML 其它部分）。

    正常路径走 `_normalize_content()`（lxml + 清洗）；基准不是合法 http(s) 时这里不动。
    """
    base = (base_url or '').strip()
    if not html or not base.lower().startswith(('http://', 'https://')):
        return html

    def fix_attr(m: re.Match) -> str:
        name, eq, dq, sq, bare = m.groups()
        quote = '"' if dq is not None else ("'" if sq is not None else '')
        value = dq if dq is not None else (sq if sq is not None else bare)
        fixed = _absolute_link(base, value)
        if fixed == value:
            return m.group(0)
        return f'{name}{eq}{quote}{fixed}{quote}'

    def fix_tag(m: re.Match) -> str:
        tag = m.group('tag').lower()
        attrs = _TAG_ATTR_RE[tag].sub(fix_attr, m.group('attrs'))
        return f"<{m.group('tag')}{attrs}>"

    return _OPEN_TAG_RE.sub(fix_tag, html)


# ---- content 默认清洗管道（2026-12-15：把祥哥 online_api 的实践三步并进默认）----
# 去 script/input、删 display:none 元素、按 detail_url 补相对链接。
# 原版 wash 的 `<script(.*?)\s</script>` 会漏掉紧凑/跨行/大写标签、display:none 区分大小写：
# 这里都修掉（实测见 memory 2026-12-15）。
_SCRIPT_PAIR_RE = re.compile(r'<script\b[^>]*>.*?</script\s*>', re.I | re.S)
_SCRIPT_TAG_RE = re.compile(r'<script\b[^>]*/?>', re.I)
_INPUT_TAG_RE = re.compile(r'<input\b[^>]*>', re.I)
_SPACES_RE = re.compile(r'\s+')
_HTTP_PREFIXES = ('http://', 'https://')


def _remove_display_none(doc) -> None:
    """删掉 `style` 含 `display:none` 的元素（整棵子树）；大小写 / 空白 / 换行不敏感。"""
    for el in list(doc.xpath('//*[@style]')):
        style = _SPACES_RE.sub('', el.get('style') or '').lower()
        if 'display:none' not in style:
            continue
        parent = el.getparent()
        if parent is not None:          # 根节点自己就是隐藏的就留着，别把整篇删空
            parent.remove(el)


def _complete_links_in_tree(doc, detail_url: str) -> None:
    """按 `detail_url` 补全 `a[href]` 和 `img/video/iframe/source[src]` 的相对地址。"""
    for tag, attrs in _LINK_TAG_ATTRS.items():
        for attr in attrs:
            for el in doc.iter(tag):
                value = el.get(attr)
                if not value:
                    continue
                fixed = _absolute_link(detail_url, value)
                if fixed != value:
                    el.set(attr, fixed)


def _wash_html_content(html_content: str) -> str:
    """去 `<script>…</script>`（含残留开标签）和 `<input>`；`.` 跨行、忽略大小写。"""
    html_content = _SCRIPT_PAIR_RE.sub('', html_content)
    html_content = _SCRIPT_TAG_RE.sub('', html_content)
    return _INPUT_TAG_RE.sub('', html_content)


def _normalize_content(html_content: str, detail_url: str) -> str:
    """详情 content 的默认处理：`删 display:none` → `补相对链接` → `去 script/input`。

    前两步用 lxml 一次解析 + 一次 `pretty_print` 序列化（会重排 HTML：多根片段包一层
    `<div>`、换行缩进、`&nbsp;` 变 `\\xa0`，README §6.6 写了）；解析失败（空壳/极脏 HTML）
    退回正则版补链接，至少不丢正文、不抛异常。
    """
    content = html_content
    base = (detail_url or '').strip()
    try:
        doc = lxml_html.fromstring(content)
        _remove_display_none(doc)
        if base.lower().startswith(_HTTP_PREFIXES):
            _complete_links_in_tree(doc, base)
        content = lxml_html.tostring(doc, pretty_print=True, encoding='unicode')
    except Exception:  # noqa: BLE001  脏 HTML 解析失败 → 正则兜底
        content = _absolutize_content(html_content, base)
    # strip：pretty_print 会在尾部带 \n，不剥掉的话第二遍归一（normalize_row 后 prepare 还会再跑）
    # 会多叠一个 \n → 测试输出与入库差一个换行（实测踩到）
    return _wash_html_content(content).strip()


def _content_is_html(config_: Any, names: tuple[str, ...] = ('content',)) -> bool:
    """`content` 字段是不是 `kind='html'`（只有 html 字段才做清洗 + 补链接）。

    字段规则在 `config['fields']`（生成脚本 / `full_config` 的形状；兼容 `parse.fields`）。
    找不到字段定义、没给 config、或 `kind` 是 `text`（默认）之类 → False，content 原样当文本。
    `names` 用来兼容 `content_from_list`（列表内嵌详情按同名/ content 字段的 kind 判断）。
    """
    if not isinstance(config_, dict):
        return False
    fields = config_.get('fields')
    if not isinstance(fields, list):
        parse = config_.get('parse')
        fields = parse.get('fields') if isinstance(parse, dict) else None
    if not isinstance(fields, list):
        return False
    for field in fields:
        if not isinstance(field, dict):
            continue
        if str(field.get('name') or '').strip() in names:
            return str(field.get('kind') or 'text').strip().lower() == 'html'
    return False


def _conventions(source: dict[str, Any], kind: str, url_hint: str = '',
                 content_is_html: bool = False) -> tuple[
        dict[str, Any], int, list[str]]:
    """约定字段归一 + 默认值：`prepare()` 和 `normalize_row()` **共用这一份规则**。

    按归属分工（2026-12-15）：列表只管 `title` / `date`（`url` 的校验由调用方 `check_url` 做），
    详情只管 `content`。返回 `(values, date_ts, filled)`。
    """
    filled: list[str] = []
    date_ts = config.DEFAULT_DATE_TS

    if kind == 'detail':
        # ---- 详情只管 content：空 → 默认；kind='html' 时才清洗/补链接 ----
        content = _as_text(source.get('content'))
        if not content.strip():
            content = config.DEFAULT_CONTENT
            filled.append('content')
        elif content_is_html and content.strip() != config.DEFAULT_CONTENT:
            # 占位串是纯文本，不能拿去 lxml 重排（会被包成 <p>…</p>，测试输出和入库就对不上了）
            content = _normalize_content(content, url_hint)
        return {'content': content}, date_ts, filled

    # ---- 列表：title / date ----
    # title：字符串；结构化值转 JSON 后非空就照用，真空才兜底
    title = _as_text(source.get('title')).strip()
    if not title:
        title = config.DEFAULT_TITLE
        filled.append('title')
    if len(title) > MAX_TITLE:
        title = title[:MAX_TITLE]

    # date：必须能归一成 %Y-%m-%d %H:%M:%S；解析不了就当没有
    date_text = _as_text(source.get('date')).strip()
    if not date_text:
        date_text = config.DEFAULT_DATE
        date_ts = config.DEFAULT_DATE_TS
        filled.append('date')
    else:
        try:
            date_text = convert_to_standard_time(date_text)
            # 发布时间比当前时间还晚（站点写错年份 / 时区偏差 / 预发布）→ 用入库时间兜底，
            # 属于“修正”不算填默认值（不计进 filled，避免 strict 把整页拦掉）
            now_text = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
            if date_text > now_text:
                date_text = now_text
            date_ts = date_to_date_ts(date_text)
        except ValueError:
            date_text = config.DEFAULT_DATE
            date_ts = config.DEFAULT_DATE_TS
            filled.append('date')

    return {'title': title, 'date': date_text}, date_ts, filled


def _detail_status_of_content(value: Any) -> str:
    """列表内嵌详情的处理状态：content 有效才 ok.，否则 ContentError: no valid data。"""
    if value is None or value == []:
        return 'ContentError: no valid data'
    return 'ok.' if _as_text(value).strip() else 'ContentError: no valid data'


def extract_detail_from_list(row: Any) -> dict[str, Any] | None:
    """把列表行里内嵌的详情（`fields['content_from_list']` dict）转成详情数据，挂在 row 内部键上。

    仅当 `content_from_list` 是 dict 时生效：
      - 从 `row['fields']` 里摘掉 `content_from_list`（不会进 payload_list）；
      - 值按详情规则归一：所有字段过 `normalize_value`，`content` 走详情的 `_conventions()`
        （空 → 默认占位；config 里 `content_from_list` / `content` 字段 kind='html' 时按列表行
        url 清洗并补相对链接）；
      - 结果写到 `row['_detail_from_list']`（内部键，不进 payload_list）：
        `{'fields': {...}, 'config': {}, 'filled': [...], 'status': 'ok.'|'ContentError: ...'}`，
        由 `save_rows` 写进文档的 `payload_detail` + 详情状态字段。

    幂等：已经摘过 `content_from_list` 的行再次调用直接返回已有结果。
    """
    if not isinstance(row, dict):
        return None
    fields = row.get('fields')
    if not isinstance(fields, dict):
        meta = row.get('_detail_from_list')
        return meta if isinstance(meta, dict) else None
    if CONTENT_FROM_LIST not in fields:
        meta = row.get('_detail_from_list')
        return meta if isinstance(meta, dict) else None
    # 解析器没取到这个字段时也会产出 key=None：特殊容器字段一律从列表字段里摘掉
    raw = fields.pop(CONTENT_FROM_LIST)
    if not isinstance(raw, dict):
        meta = row.get('_detail_from_list')
        return meta if isinstance(meta, dict) else None

    # content 里的相对链接按这条数据的 url 补全；url 不合法时退回配置里的列表地址
    _, url, _ = check_url(fields.get('url'))
    if not url:
        cfg = row.get('config')
        if isinstance(cfg, dict):
            url = str(cfg.get('url') or '')
    is_html = _content_is_html(row.get('config'), (CONTENT_FROM_LIST, 'content'))
    values, _date_ts, filled = _conventions(raw, 'detail', url, is_html)

    detail_fields: dict[str, Any] = {}
    for key, value in raw.items():
        name = str(key).strip()
        if name:
            detail_fields[name] = normalize_value(value)
    detail_fields.update(values)         # content 以详情的归一/默认结果为准

    meta = {
        'fields': detail_fields,
        'config': {},                    # 详情来自列表，没有单独一次详情请求的 config
        'filled': filled,
        'status': _detail_status_of_content(raw.get('content')),
    }
    row['_detail_from_list'] = meta
    return meta


def normalize_row(row: Any, kind: str = 'list') -> Any:
    """`before_save` 的默认实现：把约定字段归一 + 补默认值，**原地改 `row['fields']` 后返回 row**。

    和 `prepare()` 走同一个 `_conventions()`，所以脚本侧跑完测试输出的、
    入库写进 ES 的是同一份值；区别只在于这里**不拒绝**任何记录。
    按归属分工（2026-12-15）：

    - **列表**（`kind='list'`）只管 `title` / `date`（`url` 合法时补协议归一）：
      `title` 空 → `DEFAULT_TITLE`、超 `MAX_TITLE` 截断；
      `date` 走 `convert_to_standard_time()`，失败 → `DEFAULT_DATE`（不猜年份）；
      `url` 不合法就原样留着，由入库 `prepare()` 整条拒；
    - **详情**（`kind='detail'`）**只管 `content`**：空 → `DEFAULT_CONTENT`；仅当 config 里
      content 字段 `kind='html'` 才走 `_normalize_content()`（删 `display:none` → 按 `detail_url`
      补相对链接 → 去 script/input）；`title` / `date` / `url` 不补默认、不归一、不往 fields 里加。

    原地改是有意的：列表的 `save_rows(page_rows, before_save=…)` 跑在打印之前，
    打印循环读的就是 `page_rows` 里同一个 dict —— 换了新对象就对不上了。

    填了默认值时把字段名记在 `row['_filled']`（内部元数据，不进 `payload`/ES）：
    生成脚本的打印行据此标「← date 已填默认值」，`save_rows` / `save_detail` 也把它
    并入「字段不合格已填默认值」统计与 `strict` 判定。**本函数只填充、不打印**。
    """
    if not isinstance(row, dict):
        return row
    fields = row.get('fields')
    if not isinstance(fields, dict):
        return row
    url_hint = ''
    if kind == 'detail':
        cfg = row.get('config')
        if isinstance(cfg, dict):                # 详情的 url 来自 CONFIG['url']，不是字段
            url_hint = str(cfg.get('url') or '')
    else:
        # 列表里直接带了详情（content_from_list）→ 先摘出来按详情规则归一，挂到内部键
        extract_detail_from_list(row)
    values, _, filled = _conventions(fields, kind, url_hint,
                                     _content_is_html(row.get('config')))
    if kind != 'detail':                 # 列表的 url 也归一（// → https:）；详情 url 不属于 fields
        url_ok, url, _ = check_url(fields.get('url'))
        if url_ok:
            values['url'] = url
    fields.update(values)
    if filled:
        # 内部元数据（不进 payload/ES）：生成脚本的打印行据此标「← date 已填默认值」，
        # save_rows / save_detail 也把它并入「字段不合格已填默认值」统计与 strict 判定。
        # 只记不打印 —— 日志/提示归展示与入库侧，normalize_row 只负责填充。
        row['_filled'] = filled
    return row


def prepare(item: Any, kind: str = 'list',
            url_hint: str = '') -> tuple[bool, dict | None, str]:
    """把一条采集结果整理成可入库的结构。

    入参是解析器产出的 `{fields: {...}, config: {...}}`（直接给平铺 dict 也认）。
    返回 `(ok, record, reason)`：

        record = {'url': str, 'title': str, 'payload': {'fields': …, 'config': …},
                  'filled': ['title', …]}

    **`url` 是列表的唯一硬要求**：它是 `_id`（去重）和列表↔详情关联的唯一依据。
    缺了、或不是 http(s) 绝对地址（`javascript:void(0)` / `#` 这类）就整条拒 ——
    **不再兜底**：兜一个固定地址会让所有坏数据撞同一个 `_id`，只留一条。

    **约定字段**（2026-12-15 追回最初分工）：
    - 列表：`title` / `url` / `date`（+ `payload['date_ts']`，13 位毫秒，给 ES 排序/范围查询）；
    - 详情：**只管 `content`**。不做 url 校验（详情的身份是 `PLATFORM_DATA_ID`，与 url 无关；
      `url_hint` 只作 content 半截链接补全的基准），`title` / `date` 不补默认、不校验格式。

    取不到/空/格式不对时按 `config.DEFAULT_*` 填，并在 `record['filled']` 里记下填了哪个。
    """
    label = '详情记录' if kind == 'detail' else '列表记录'
    if not isinstance(item, dict):
        return False, None, f'{label}不是字典（{type(item).__name__}）'

    # 复制一份：本函数是纯函数，不该把兜底值写回调用方的 dict
    inner = item.get('fields')
    source = dict(inner) if isinstance(inner, dict) else dict(item)

    url = ''
    if kind != 'detail':
        ok, url, why = check_url(source.get('url') or url_hint)
        if not ok:
            return False, None, why

    values, date_ts, filled = _conventions(
        source, kind, url_hint, _content_is_html(item.get('config')))
    if kind != 'detail':
        values['url'] = url          # 列表：校验时补过协议，以这个为准

    fields: dict[str, Any] = {}
    for key, value in source.items():
        name = str(key).strip()
        # content_from_list 是列表内嵌详情的容器，不留在 payload_list.fields 里
        if name and not (kind != 'detail' and name == CONTENT_FROM_LIST):
            fields[name] = normalize_value(value)
    # 约定字段最后写——列表覆盖 title/url/date，详情只覆盖 content；详情其它字段保持原样
    fields.update(values)

    payload: dict[str, Any] = {'fields': fields}
    if isinstance(item.get('config'), dict):
        payload['config'] = normalize_value(item['config'])
    if kind != 'detail':
        payload['date_ts'] = date_ts     # 和 fields 平级，进 payload_list

    try:
        body = json.dumps(payload, ensure_ascii=False)
    except (TypeError, ValueError) as exc:      # 理论上 normalize 之后不会走到，兜个底
        return False, None, f'字段无法序列化：{exc}'
    size = len(body.encode('utf-8'))
    if size > MAX_PAYLOAD:
        # 不做静默截断：截了用户也不知道数据被动过，不如说清楚是谁太大
        sizes = sorted(((k, len(json.dumps(v, ensure_ascii=False).encode('utf-8')))
                        for k, v in fields.items()), key=lambda kv: -kv[1])[:3]
        hint = '、'.join(f'{k}({n // 1024}KB)' for k, n in sizes if n)
        return False, None, (f'字段太大（合计 {size // 1024} KB，上限 {MAX_PAYLOAD // 1024} KB）'
                             + (f'；最大的是 {hint}' if hint else ''))

    title = values.get('title')
    if title is None:                       # 详情不管 title：有就原样返回，没有就空
        title = _as_text(source.get('title')).strip()
    return True, {'url': url, 'title': title,
                  'payload': payload, 'filled': filled}, ''


def brief(item: Any, limit: int = 60) -> str:
    """日志里标识一条记录：给 url 或标题，别打整条。"""
    if not isinstance(item, dict):
        return f'<{type(item).__name__}>'
    # 记录形状是 {fields, config}；兼容直接给平铺 dict 的老调用
    source = item.get('fields') if isinstance(item.get('fields'), dict) else item
    text = str(source.get('url') or source.get('title') or '').strip()
    return (text[:limit] + '…') if len(text) > limit else (text or '（无 url / 标题）')
