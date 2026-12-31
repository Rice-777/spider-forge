# -*- coding: utf-8 -*-
"""解析：字段规则全部来自 CONFIG["fields"]，这里只负责“怎么取”。

XPathParser：先锚定数据容器，再在每条记录里用相对 XPath 取值；
JsonParser：先按 JSON_ROOT 取列表，再按 a.b[0] / a.items[*].title 取值。
"""

from __future__ import annotations

import json
import re
from typing import Any, Iterator
from urllib.parse import urljoin

from .config import ATTR_LIKE, full_config



# 已经提示过「XPath 被规范化」的字段（每页都会新建 parser，别刷屏）
_FIXED_FIELDS: set[tuple[str, str, str]] = set()


def normalize_field(field: dict[str, Any]) -> dict[str, Any]:
    """把「取属性」写歪的 XPath 拉回正轨（只处理 `kind=attr`）。

    运行时只看 expr：`./a[1]` 取到的是 <a> 的文字（链接会变成 base+标题），
    `./a[1]/href` 命中 0 个节点。生成页产出的代码本来就带 `/@attr`，
    但手改 CONFIG 时很容易漏掉或多写一层，这里兜一次，并打印改成了什么。

    expr 里已经出现 `/@` 的一律不动 —— 那是用户明确写的属性，猜错更麻烦。
    """
    kind = (field.get('kind') or '').strip()
    attr = (field.get('attr') or '').strip()
    expr = (field.get('expr') or '').strip()
    if kind != 'attr' or not attr or not expr or '/@' in expr:
        return field
    fixed = expr.rstrip('/')
    if fixed.endswith('/' + attr):
        # 把属性当子元素写了：./a[1]/href → ./a[1]/@href
        fixed = fixed[: -len(attr) - 1] + '/@' + attr
    else:
        # 只写到元素：./a[1] → ./a[1]/@href
        fixed = fixed + '/@' + attr
    if fixed == expr:
        return field
    key = (field.get('name') or '', expr, attr)
    if key not in _FIXED_FIELDS:
        _FIXED_FIELDS.add(key)
        print(f"[parser] {field.get('name')} 的 XPath 已按「取属性 {attr}」规范化：{expr} → {fixed}")
    out = dict(field)
    out['expr'] = fixed
    return out


class BaseParser:
    """解析器基类：字段登记在 set_up，子类实现 parse()。"""

    def __init__(self, config: dict[str, Any] | None = None) -> None:
        # 完整配置：默认值 + page / parse 的子默认值都补齐，入库记录能自解释
        self.config = full_config(config)
        # 入库用的那份：`_` 开头的是运行时令牌（`_page` 页码 / `_target` 打印用的一行描述），
        # 只服务于本次运行的日志和提示，别进库 —— 页码从 url / params / data 里本来就看得出
        self.record = {key: value for key, value in self.config.items()
                       if not key.startswith('_')}
        self.set_up()

    def set_up(self) -> None:
        self.fields = [f for f in (self.config.get('fields') or []) if f.get('expr')]

    def __call__(self, content: str) -> Iterator[dict[str, Any]]:
        """统一出口：每条记录都包成 `{fields, config}`。

        `fields` 是解析出来的字段，`config` 是**这一页**的完整配置，且
        `url` / `method` / `headers` / `params` / `data` 已被 fetcher 改写成
        「真正发出去的样子」—— 排查"这条数是怎么来的"时不用再回头猜当时发了什么。
        `_page` / `_target` 这类运行时令牌不进库（见 `self.record`）。

        下游（`save_rows` / `save_detail` / `before_save`）只认这个形状；
        要用标题 / 链接 / 时间，都去 `row['fields']` 里取。
        """
        for row in self.parse(content):
            yield {'fields': row, 'config': self.record}

    def parse(self, content: str) -> Iterator[dict[str, Any]]:
        raise NotImplementedError


class XPathParser(BaseParser):
    """HTML：容器 + 相对 XPath。"""

    def set_up(self) -> None:
        super().set_up()
        # 只有 XPath 才有「取属性」这回事；JSON 字段的 expr 是 a.b[0] 这种，别去动它
        self.fields = [normalize_field(f) for f in self.fields]
        parse = self.config.get('parse') or {}
        self.item_xpath = parse.get('item_xpath') or ''
        self.abs_url = bool(parse.get('abs_url', True))
        self.base_url = self.config.get('url') or ''

    def parse(self, content: str) -> Iterator[dict[str, Any]]:
        from lxml import etree

        tree = etree.HTML(content, parser=etree.HTMLParser(recover=True))
        if tree is None:
            raise ValueError('HTML 解析失败，响应内容可能不是有效 HTML')

        nodes = tree.xpath(self.item_xpath) if self.item_xpath else [tree]
        if not nodes:
            # 翻到空页是正常的收尾信号，只有第 1 页就没匹配到才值得提示（多半是容器写错了）
            if int(self.config.get('_page') or 1) == 1:
                print(f'[parser] 没有匹配到数据容器：{self.item_xpath}')
            return

        first = True
        for node in nodes:
            row = {field['name']: self._extract(node, field) for field in self.fields}
            if first:
                self._warn_missing(row)
                first = False
            yield row

    def _warn_missing(self, row: dict[str, Any]) -> None:
        """第一条记录就有字段取不到值时提示一次。

        `/title`、`/href` 这种「把属性当子元素」的写法会命中 0 个节点，整页全是空值，
        光看结果很难发现是哪条规则的问题。只提示第一条，不刷屏。
        """
        bad = []
        for field in self.fields:
            value = row.get(field['name'])
            if value not in (None, '', []):
                continue
            expr = (field.get('expr') or '').strip()
            tail = expr.rstrip('/').rsplit('/', 1)[-1] if '/' in expr else ''
            hint = ''
            # 只有结尾是「常见属性名」才这么提示；./span、./div 这种是标签名，别误报
            if field.get('kind') != 'attr' and (tail or '').lower() in ATTR_LIKE:
                hint = f'（/{tail} 像是属性名：要写成 /@{tail}，或把类型改成「取属性」）'
            bad.append(f"{field['name']} ← {expr}{hint}")
        if bad:
            print('[parser] 第一条记录上这些字段没取到值（字段本身允许为空可忽略）：')
            for line in bad[:6]:
                print('  · ' + line)
            if len(bad) > 6:
                print(f'  · …还有 {len(bad) - 6} 个')

    def _extract(self, node: Any, field: dict[str, Any]) -> Any:
        """按字段配置取值：many / html / 文本 / 属性（href 自动补全）。"""
        nodes = node.xpath(field['expr'])
        href = self._is_href(field)
        if field.get('many'):
            values = self._many(nodes)
            return [self._abs(value) for value in values] if href else values
        if field.get('kind') == 'html':
            return self._outer_html(nodes)
        value = self._one(nodes)
        return self._abs(value) if href else value

    @staticmethod
    def _is_href(field: dict[str, Any]) -> bool:
        """是不是「链接」字段：选了属性 href，或表达式本身就以 @href 结尾。

        只看 kind 会漏掉手写 `./a/@href` 但 kind 还是 text 的情况——那样入库的
        是相对地址，翻页去重和详情跟进都会对不上。
        """
        if field.get('kind') == 'attr' and (field.get('attr') or '') == 'href':
            return True
        return (field.get('expr') or '').rstrip().endswith('/@href')

    # ---------------- 取值工具 ----------------
    @staticmethod
    def _norm(nodes: list[Any]) -> list[str]:
        """把 XPath 结果统一成去空白、去空的字符串列表。"""
        values: list[str] = []
        for node in nodes:
            if isinstance(node, str):
                text = node
            elif hasattr(node, 'itertext'):  # lxml 元素：拼出所有文本节点
                text = ''.join(node.itertext())
            else:
                text = str(node)
            text = re.sub(r"\s+", ' ', text).strip()
            if text:
                values.append(text)
        return values

    @classmethod
    def _one(cls, nodes: list[Any]) -> str | None:
        """取第一条命中结果：expr 没命中 → `None`；命中了但文本为空 → `''`。

        详情靠这个区分 `ParserError`（expr 未命中）和 `ContentError: no valid data`（命中但空）。
        """
        if not nodes:
            return None
        values = cls._norm(nodes)
        return values[0] if values else ''

    @classmethod
    def _many(cls, nodes: list[Any]) -> list[str]:
        """取全部命中结果。"""
        return cls._norm(nodes)

    @staticmethod
    def _outer_html(nodes: list[Any]) -> str | None:
        """把命中的元素序列化成 HTML 片段（没命中 → None；命中但无元素 → ''）。"""
        from lxml import etree

        if not nodes:
            return None
        for node in nodes:
            if hasattr(node, 'itertext'):
                return etree.tostring(node, encoding='unicode', method='html').strip()
        return ''
        return None

    def _abs(self, value: str | None) -> str | None:
        """相对链接补成绝对地址（CONFIG["parse"]["abs_url"] 关掉就原样返回）。"""
        if not value or not self.abs_url:
            return value
        return urljoin(self.base_url, value)


class JsonParser(BaseParser):
    """JSON：列表根路径 + 字段路径。"""

    STEP_RE = re.compile(r"([^.\[\]]+)|\[(\d+|\*)\]")

    def set_up(self) -> None:
        super().set_up()
        self.root = (self.config.get('parse') or {}).get('json_root') or ''

    def parse(self, content: str) -> Iterator[dict[str, Any]]:
        payload = json.loads(content)
        nodes = self._flatten(self._query(payload, self.root))
        if not isinstance(nodes, list):
            nodes = [nodes]

        for node in nodes:
            # 非对象节点（典型：接口没有更多数据时 `{"aweme_list": null}`；也可能是字符串/数字）
            # 不是一条记录，直接跳过 —— 交给外层「空页 → 停止翻页」判定。
            # 以前这里 yield {'value': node}，`null` 会变成一条 fields={'value': None} 的假记录，
            # 让 `if not page_rows` 永远不成立，是第 4 页收尾不了的根因（2026-12-19）。
            if not isinstance(node, dict):
                continue
            yield {field['name']: self._get(node, field['expr']) for field in self.fields}

    # ---------------- 取值工具 ----------------
    @staticmethod
    def _flatten(hits: list[Any]) -> list[Any]:
        """把命中结果拆一层。

        根路径常常直接指向数组（如 json_root=data.list），`_query` 取到的是
        「一个数组」而不是「一堆记录」，不拆就会把整个数组当成一条记录。
        """
        flat: list[Any] = []
        for hit in hits:
            if isinstance(hit, list):
                flat.extend(hit)
            else:
                flat.append(hit)
        return flat

    @classmethod
    def _query(cls, data: Any, path: str) -> list[Any]:
        """按 a.b[0].c 或 a.items[*].title 形式的路径取值，返回全部命中。"""
        current: list[Any] = [data]
        for name, index in cls.STEP_RE.findall(path or ''):
            nxt: list[Any] = []
            for node in current:
                if name:
                    if isinstance(node, dict) and name in node:
                        nxt.append(node[name])
                elif index == '*':
                    if isinstance(node, list):
                        nxt.extend(node)
                elif index:
                    if isinstance(node, list) and -len(node) <= int(index) < len(node):
                        nxt.append(node[int(index)])
            current = nxt
        return current

    @classmethod
    def _get(cls, node: Any, path: str) -> Any:
        """取路径上的第一个值。"""
        hits = cls._query(node, path)
        return hits[0] if hits else None


def build_parser(config: dict[str, Any] | None = None) -> BaseParser:
    """按 CONFIG["parse"]["mode"] 选解析实现。"""
    mode = ((config or {}).get('parse') or {}).get('mode')
    if mode == 'json':
        return JsonParser(config)
    return XPathParser(config)
