# -*- coding: utf-8 -*-
# -------------------------------------------------
# File:          store_class.py
# IDE:           PyCharm
# Description:   代码库 / 列表数据 / 详情数据的读写
# Author:        Rice
# date:          2026/11/13
# -------------------------------------------------
"""存储层：codes 的增删改查 + 采集数据（`sf_data_raw`）的查询。

写数据发生在执行子进程里（根目录 `platform_api.py`），「入库」是运行的一部分
（临时代码里多几行），不是事后动作。

约定：

  - **一条 url 一条文档**，`_id` = `sha256(https 化的 url)`，全局唯一；
    列表写 `payload_list`、详情写 `payload_detail`，同一个 `_id` 是同一条记录；
  - 一条数据永远归「第一次采到它的配置」（列表和详情都不会抢别人的行）；
  - 返回给前端的行结构就是接口结构，不再二次转换（字段名与 static/*.js 对齐）。
"""
from __future__ import annotations

import ast
import json
import operator
from datetime import datetime, timedelta
from typing import Any

from elasticsearch import helpers

from store.store_utils import (COLLECT_INTERVAL_DEFAULT, INDEX_AUTH, INDEX_CODES,
                               INDEX_DATA, INDEX_SNIPPETS, code_id_of,
                               ensure_indices, get_client, now, seq,
                               text_time_to_ms)
from forge.forge_utils import generate as _generate


# 「内容」字段：改这些才算这份配置被更新过（刷新 updated_at / seq）。
# 配置快照是生成时的记录，改它只是修"来路记录"，不该让配置看起来刚更新过；
# 名称不能改（是主键），所以也不在这里。
CONTENT_FIELDS = ('code_list', 'code_detail', 'compose_list', 'compose_detail')

# 配置快照：列表 / 详情各一份（和 `code_*` / `compose_*` 对齐）。
# 以前只有一个 `config_json`，列表页和详情页互相覆盖。
CONFIG_FIELDS = ('config_list', 'config_detail')


def _kind_of(config_field: str) -> str:
    """`config_detail` → 'detail'，`config_list` → 'list'。"""
    return 'detail' if config_field.endswith('_detail') else 'list'


_ALLOWED_BINOPS = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
    ast.FloorDiv: operator.floordiv,
    ast.Mod: operator.mod,
    ast.Pow: operator.pow,
}


def _safe_config_value(node: ast.AST, env: dict[str, Any]) -> Any:
    """受限 AST 求值：只认字面量 / 已赋值的简单变量 / 纯运算，不执行用户代码。"""
    if isinstance(node, ast.Constant):
        return node.value
    if isinstance(node, ast.Name):
        if node.id in env:
            return env[node.id]
        raise ValueError(f'未定义变量 {node.id}')
    if isinstance(node, ast.List):
        return [_safe_config_value(item, env) for item in node.elts]
    if isinstance(node, ast.Tuple):
        return tuple(_safe_config_value(item, env) for item in node.elts)
    if isinstance(node, ast.Set):
        return {_safe_config_value(item, env) for item in node.elts}
    if isinstance(node, ast.Dict):
        out: dict[Any, Any] = {}
        for key_node, value_node in zip(node.keys, node.values):
            if key_node is None:          # {**base, ...}
                extra = _safe_config_value(value_node, env)
                if not isinstance(extra, dict):
                    raise ValueError('dict 解包的不是 dict')
                out.update(extra)
            else:
                out[_safe_config_value(key_node, env)] = _safe_config_value(value_node, env)
        return out
    if isinstance(node, ast.UnaryOp):
        value = _safe_config_value(node.operand, env)
        if isinstance(node.op, ast.USub):
            return -value
        if isinstance(node.op, ast.UAdd):
            return +value
        if isinstance(node.op, ast.Not):
            return not value
        raise ValueError('不支持的运算符')
    if isinstance(node, ast.BinOp):
        func = _ALLOWED_BINOPS.get(type(node.op))
        if func is None:
            raise ValueError('不支持的二元运算')
        try:
            return func(_safe_config_value(node.left, env), _safe_config_value(node.right, env))
        except Exception as exc:  # noqa: BLE001
            raise ValueError(f'运算失败: {exc}') from exc
    if isinstance(node, ast.JoinedStr):
        parts = []
        for item in node.values:
            if isinstance(item, ast.Constant):
                parts.append(str(item.value))
            elif isinstance(item, ast.FormattedValue):
                value = _safe_config_value(item.value, env)
                if item.conversion == ord('s'):
                    value = str(value)
                elif item.conversion == ord('r'):
                    value = repr(value)
                elif item.conversion == ord('a'):
                    value = ascii(value)
                try:
                    if item.format_spec is not None:
                        parts.append(format(value, _safe_config_value(item.format_spec, env)))
                    else:
                        parts.append(format(value))
                except Exception as exc:  # noqa: BLE001
                    raise ValueError(f'f-string 格式化失败: {exc}') from exc
            else:
                raise ValueError('不支持的 f-string')
        return ''.join(parts)
    if isinstance(node, ast.Subscript):
        container = _safe_config_value(node.value, env)
        key = _safe_config_value(node.slice, env)
        try:
            return container[key]
        except Exception as exc:  # noqa: BLE001
            raise ValueError(f'下标取值失败: {exc}') from exc
    raise ValueError(f'不支持的表达式 {type(node).__name__}')


def config_from_code(code: str) -> dict[str, Any] | None:
    """从用户代码里的 `CONFIG` 定义取配置快照 —— `_full_config_json` 的反方向。

    返回 `None` 表示「这段代码里压根没有 CONFIG」（手写脚本）；
    抛 `ValueError` 表示「有 CONFIG 但取不出来」（含无法静态求值的变量/调用，或不是 dict）；
    语法错误会让 `ast.parse` 抛 `SyntaxError`，由调用方转成 400。

    允许 `CONFIG: dict[...] = {...}` / `CONFIG = {...}`，以及同文件前面定义的简单变量
    （dict/list/数字/字符串/简单运算，如 `headers = {...}` 再写进 CONFIG）、f-string、
    `CONFIG['x'] = ...`、`CONFIG.update({...})`；**不执行任何用户代码**。
    """
    tree = ast.parse(code)
    env: dict[str, Any] = {}
    config: dict[str, Any] | None = None
    found = False
    failed = False

    def assign_value(target: ast.AST, value_node: ast.AST) -> None:
        nonlocal config, found, failed
        if isinstance(target, ast.Name):
            if target.id == 'CONFIG':
                found = True
                try:
                    cfg = _safe_config_value(value_node, env)
                except ValueError:
                    failed = True
                    return
                if isinstance(cfg, dict):
                    config = cfg
                    env['CONFIG'] = cfg
                else:
                    failed = True
                return
            try:
                env[target.id] = _safe_config_value(value_node, env)
            except ValueError:
                env.pop(target.id, None)
            return
        if (isinstance(target, ast.Subscript)
                and isinstance(target.value, ast.Name)
                and target.value.id == 'CONFIG'):
            try:
                key = _safe_config_value(target.slice, env)
                value = _safe_config_value(value_node, env)
            except ValueError:
                failed = True
                return
            if config is None:
                failed = True
                return
            config[key] = value
            return

    for node in tree.body:
        if isinstance(node, ast.AnnAssign):
            if node.value is not None:
                assign_value(node.target, node.value)
            continue
        if isinstance(node, ast.Assign) and len(node.targets) == 1:
            assign_value(node.targets[0], node.value)
            continue
        if isinstance(node, ast.Expr) and isinstance(node.value, ast.Call):
            call = node.value
            func = call.func
            if (isinstance(func, ast.Attribute) and isinstance(func.value, ast.Name)
                    and func.value.id == 'CONFIG' and func.attr == 'update'):
                if config is None:
                    failed = True
                    continue
                try:
                    if call.args:
                        extra = _safe_config_value(call.args[0], env)
                        if not isinstance(extra, dict):
                            raise ValueError('update 参数不是 dict')
                        config.update(extra)
                    for keyword in call.keywords:
                        if keyword.arg is None:
                            raise ValueError('不支持的 update 参数')
                        config[keyword.arg] = _safe_config_value(keyword.value, env)
                except ValueError:
                    failed = True
    if not found:
        return None
    if failed or config is None:
        raise ValueError('CONFIG 不是纯字面量（含未定义变量或函数调用），无法自动提取')
    return config


def _time_or(value: Any, fallback: str) -> str:
    """导出文件里的时间（`YYYY-MM-DD HH:MM:SS`）能用就用，格式不对退回当前时间。

    导入时恢复原时间是为了「清库 → 恢复」之后列表看起来还是原来的样子；
    手改坏了也不该让整份配置导不进来，所以是「退回」而不是报错。
    """
    text = str(value or '').strip()
    try:
        datetime.strptime(text, '%Y-%m-%d %H:%M:%S')
    except ValueError:
        return fallback
    return text


def _full_config_json(cfg: Any, base_url: str = '',
                      kind: str = 'list') -> dict[str, Any]:
    """把一份配置快照整理成生成页「完整配置」看到的那份 CONFIG（`config_list` / `config_detail`）。

    做法是直接走 `generate(..., full=True)`，再从生成的代码里把 `CONFIG` 字面量取出来，
    **不是**自己再拼一遍默认值 —— 两份实现一定会漂，而这正是"库里看到的和页面看到的
    不是一回事"的根源。代价是保存时多一次生成（毫秒级）。

    有意为之的副作用：配置快照从此是内核形状，表单专有的 `fetch` / `json_root` /
    字段 `label` / `page.sample` 不会出现。拿它重新生成仍然等价 —— `generate()` 已经
    能读顶层的 `engine` / `impersonate`。
    """
    seed = {key: value for key, value in (cfg or {}).items() if value is not None}
    url = seed.get('url')
    if isinstance(url, str) and url.startswith('/') and base_url:
        # 「存什么就是实际要请求什么」，不依赖生成时的 base_url 兜底
        seed['url'] = base_url.rstrip('/') + url
    try:
        # kind 必须跟着走：详情配置按 list 生成会带上翻页/容器那套，
        # 而且详情代码的 CONFIG 没有 parse 块，走错分支字段会丢。
        code = _generate(seed, full=True, kind=kind)['code']
        for node in ast.parse(code).body:
            if (isinstance(node, ast.AnnAssign)
                    and getattr(node.target, 'id', '') == 'CONFIG'):
                return ast.literal_eval(node.value)
    except Exception:      # noqa: BLE001  生成失败就退回原始快照，别让保存整个失败
        return seed
    return seed


def _fields_of(payload: Any) -> dict[str, Any]:
    """从 `payload_list` / `payload_detail` 里取 `fields`（拿不到就空 dict）。

    记录形状是 `{fields: {...}, config: {...}}`；字段是唯一真相，顶层不再冗余。
    """
    inner = payload.get('fields') if isinstance(payload, dict) else None
    return inner if isinstance(inner, dict) else {}


class CodeStore:
    """ES 上的三个索引，一个类管到底。"""

    def init(self) -> None:
        """建索引（幂等）；ES 起来晚了由 `es_health()` 首次探测成功后补一次。"""
        ensure_indices()

    @staticmethod
    def get_raw(index: str, doc_id: str) -> dict:
        """取任意索引里的**原始文档**（`_id` / `_index` / `_version` / `_source` 全都给）。

        两个页面共用：配置原文（sf_codes）、采集数据原文（sf_data_raw）。
        想看 ES 里到底存了什么，不必再开 kibana。
        """
        res = get_client().get(index=index, id=str(doc_id), ignore=[404])
        if not res.get('found'):
            return {'found': False, 'index': index, 'id': str(doc_id), 'source': {}}
        return {'found': True, 'index': res['_index'], 'id': res['_id'],
                'version': res.get('_version'), 'source': res['_source']}

    def get_doc(self, code_id: str) -> dict:
        """`sf_codes` 的原始文档（首页「查看配置」用）。"""
        return self.get_raw(INDEX_CODES, code_id)

    # ------------------------------------------------------------ codes

    def list_codes(self, keyword: str = '', limit: int = 50, offset: int = 0,
                   tag: str = '', date: str = '',
                   date_field: str = 'created_at') -> dict:
        """配置列表。

        `keyword`（接口参数 `q`）对**名称 / 标签 / 备注 / `config_list.url`** 做包含匹配（大小写不敏感），
        对 `_id` 做精确匹配（完整 `_id` 相等）；
        `tag` 为标签包含匹配；`date` 是 `YYYY-MM-DD`，配 `date_field` 指定按哪个时间
        （`created_at` 创建 / `updated_at` 更新 / `last_run_at` 上一次成功运行）做前缀筛；
        `date` 格式错或 `date_field` 不认识抛 `ValueError`。
        """
        es = get_client()
        must: list[dict] = []
        if keyword:
            like = {'value': f'*{keyword}*', 'case_insensitive': True}
            must.append({'bool': {'should': [
                {'wildcard': {'name.keyword': like}},
                {'wildcard': {'tags': like}},
                {'wildcard': {'note.keyword': like}},
                {'wildcard': {'config_list.url': like}},   # 配置里列表抓取的 URL（包含匹配）
                {'ids': {'values': [keyword]}},            # 配置 _id 精确匹配
            ], 'minimum_should_match': 1}})
        tag = str(tag or '').strip()
        if tag:
            # 标签支持「包含」筛选：如「政务」也能命中「政务>财政」
            must.append({'wildcard': {'tags': {
                'value': f'*{tag}*', 'case_insensitive': True}}})
        if date:
            field = str(date_field or 'created_at')
            if field not in ('created_at', 'updated_at', 'last_run_at'):
                raise ValueError(f'date_field 只能是 created_at / updated_at / last_run_at：{date_field!r}')
            try:
                datetime.strptime(date, '%Y-%m-%d')
            except ValueError as exc:
                raise ValueError(f'date 格式应为 YYYY-MM-DD：{date!r}') from exc
            must.append({'prefix': {field: date}})
        body = {
            'query': {'bool': {'must': must}} if must else {'match_all': {}},
            # `id` 字段已删（外层 _id 就是它），兜底排序改用名称
            'sort': [{'seq': {'order': 'desc'}}, {'name.keyword': {'order': 'asc'}}],
            'from': int(offset), 'size': int(limit),
            # 不取代码正文：一份配置的代码几十 KB，列表页用不到
            '_source': {'excludes': ['code_list', 'code_detail', *CONFIG_FIELDS]},
        }
        res = es.search(index=INDEX_CODES, body=body)
        hits = res['hits']['hits']
        ids, rows = [], []
        for hit in hits:
            src = hit['_source']
            ids.append(hit['_id'])
            rows.append({
                'id': hit['_id'],
                'name': src.get('name', ''),
                # 注入规则按类型分开报：列表列显示列表那份、详情列显示详情那份，
                # 合成一个布尔会让「只有详情带规则」看起来像列表也带了。
                'has_compose_list': bool(src.get('compose_list')),
                'has_compose_detail': bool(src.get('compose_detail')),
                'note': src.get('note', ''),
                'tags': src.get('tags') or [],
                'enabled': bool(src.get('enabled', False)),
                'interval': int(src.get('interval') or COLLECT_INTERVAL_DEFAULT),
                'next_run_at': int(src.get('next_run_at') or 0),
                'created_at': src.get('created_at', ''),
                'updated_at': src.get('updated_at', ''),
                # 「上一次成功运行」（列表入库时写；没跑过就是空串）
                'last_run_at': src.get('last_run_at', ''),
                'list_count': 0,
                'detail_count': 0,
            })
        self._fill_counts(rows, ids)
        return {'items': rows, 'total': res['hits']['total']['value'],
                'limit': int(limit), 'offset': int(offset)}

    @staticmethod
    def _fill_counts(rows: list[dict], ids: list) -> None:
        """每个任务的「有列表的条数 / 有详情的条数」：**一次请求**、两个 filter 子聚合。

        以前是两次 search（payload_list / payload_detail 各一次），结果一样但要往返两趟。
        现在把 exists 移到聚合里当 filter 子聚合，query 只按 code_id 收窄。
        `size` 用本页的 id 数（原来的 1000 是写死的，配置超过 1000 份时计数会静默变 0）。
        """
        if not ids:
            return
        res = get_client().search(index=INDEX_DATA, body={
            'size': 0,
            'query': {'terms': {'code_id': ids}},
            'aggs': {'by_code': {
                'terms': {'field': 'code_id', 'size': len(ids)},
                'aggs': {
                    'has_list': {'filter': {'exists': {'field': 'payload_list'}}},
                    'has_detail': {'filter': {'exists': {'field': 'payload_detail'}}},
                },
            }},
        })
        by_id = {row['id']: row for row in rows}
        for bucket in res['aggregations']['by_code']['buckets']:
            row = by_id.get(bucket['key'])
            if row is None:            # 聚合里出现了本页之外的 code_id（不该有，兜个底）
                continue
            row['list_count'] = bucket['has_list']['doc_count']
            row['detail_count'] = bucket['has_detail']['doc_count']

    def get_code(self, code_id: str) -> dict | None:
        res = get_client().get(index=INDEX_CODES, id=str(code_id), ignore=[404])
        if not res.get('found'):
            return None
        src = res['_source']
        src['id'] = str(code_id)          # 外层 _id 就是它，不单独存字段
        return src

    @staticmethod
    def code_id_of(name: str) -> str:
        """名称 → 配置 id（sha256）；前端/脚本要「按名称查」时用同一个算法。"""
        return code_id_of(name)

    def find_by_name(self, name: str) -> dict | None:
        """按名称取配置（保存前判断「是否已存在」用）。"""
        return self.get_code(code_id_of(name))

    @staticmethod
    def replace_fields(code_id: str, doc: dict[str, Any], refresh: bool = True) -> None:
        """把给定字段**整体替换**进那一条（不是递归合并）。

        ES 的 `update(doc=...)` 对嵌套对象是合并语义：传 `{"config_list": {"url": "x"}}`
        只改 url，旧的 `data` 还在 —— 于是"表格里删掉一个键、保存后又复活"。
        `config_list` / `config_detail` 是 object，这个坑一定会踩，所以统一用 script 逐字段赋值。
        字段名只来自调用方白名单，不拼用户输入。
        """
        params: dict[str, Any] = {}
        parts: list[str] = []
        for index, (key, value) in enumerate(doc.items()):
            params[f'v{index}'] = value
            parts.append(f'ctx._source.{key} = params.v{index}')
        get_client().update(index=INDEX_CODES, id=str(code_id),
                            script={'source': '; '.join(parts), 'params': params},
                            refresh=refresh)

    @staticmethod
    def json_obj(value: Any) -> Any:
        """把 `config_list` / `config_detail` / `compose_*` 统一成**对象**再入库。

        接口仍然容忍 JSON 文本（前端、外部脚本都爱传字符串），但 ES 里只存对象 ——
        mapping 是 `object`，塞字符串会 `object mapping ... found a concrete value`。
        空串 / 空值 → `{}`；解析失败就原样回退（不在这里报错，交给接口层 400）。
        """
        if value is None or isinstance(value, dict):
            return value
        text = str(value).strip()
        if not text:
            return {}
        try:
            obj = json.loads(text)
        except ValueError:
            return value            # 交给上层报错，别在这里悄悄吞掉
        return obj if isinstance(obj, dict) else {'value': obj}

    @staticmethod
    def _schedule_fields(old: dict[str, Any], fields: dict[str, Any]) -> dict[str, int]:
        """根据这次改动算出要顺带写的 `next_run_at`（ms；0 = 立即到期）。

        - 停用 → 启用：置 0，下一轮立即跑，不用等上一轮算的间隔；
        - 改了 `interval`：按 `last_run_at + 新间隔` 重算（没跑过 → 0，立即到期）；
        - 其它情况不动 `next_run_at`（由列表保存 / runner 运行后推进）。
        """
        old_enabled = bool(old.get('enabled', False))
        new_enabled = bool(fields.get('enabled', old_enabled))
        if 'enabled' in fields and new_enabled and not old_enabled:
            return {'next_run_at': 0}
        old_interval = int(old.get('interval') or COLLECT_INTERVAL_DEFAULT)
        if 'interval' in fields and int(fields['interval']) != old_interval:
            last_ms = text_time_to_ms(old.get('last_run_at') or '')
            return {'next_run_at': (last_ms + int(fields['interval']) * 1000) if last_ms else 0}
        return {}

    def save_code(self, payload: dict[str, Any], base_url: str = '') -> tuple[str, bool]:
        """按名称存配置信息：同名就是同一份（返回值第二项表示是否新建）。

        注意是**部分更新**：列表存一次只写 `code_list`，详情存一次只写 `code_detail`，
        两者落到同一行、互不覆盖——这正是「按名称对应配置」的核心。
        `compose_list` / `compose_detail` 是运行时注入规则（JSON 文本），跟着各自的代码走。
        """
        name = (payload.get('name') or '').strip()
        code_id = code_id_of(name)
        es = get_client()
        fields = {key: payload[key]
                  for key in (*CONFIG_FIELDS, 'code_list', 'code_detail',
                              'compose_list', 'compose_detail',
                              'note', 'tags', 'enabled', 'interval')
                  if key in payload}
        for key in (*CONFIG_FIELDS, 'compose_list', 'compose_detail'):
            if key in fields:
                fields[key] = self.json_obj(fields[key])
        # 落库前补成完整配置（full=True）：库里存的是「生成页『完整配置』那份」，
        # 默认值也要写出来，别人拿到这份配置能直接看懂有哪些可调项。
        for key in CONFIG_FIELDS:
            if isinstance(fields.get(key), dict):
                fields[key] = _full_config_json(fields[key], base_url,
                                                kind=_kind_of(key))
        ts = now()

        old_res = es.get(index=INDEX_CODES, id=code_id,
                         _source=['enabled', 'interval', 'next_run_at', 'last_run_at'],
                         ignore=[404])
        if old_res.get('found'):
            old_src = old_res.get('_source') or {}
            doc = {**fields, 'name': name, 'updated_at': ts, 'seq': seq(),
                   **self._schedule_fields(old_src, fields)}
            self.replace_fields(code_id, doc)
            return code_id, False

        doc = {'name': name, 'config_list': {}, 'config_detail': {},
               'code_list': '', 'code_detail': '',
               'compose_list': {}, 'compose_detail': {},
               'note': '', 'tags': [], 'enabled': False,
               'interval': COLLECT_INTERVAL_DEFAULT, 'next_run_at': 0,
               'last_run_at': '', **fields,
               'created_at': ts, 'updated_at': ts, 'seq': seq()}
        es.index(index=INDEX_CODES, id=code_id, document=doc, refresh=True)
        return code_id, True

    def update_code(self, code_id: str, payload: dict[str, Any],
                    base_url: str = '') -> bool:
        """改代码 / 配置。名称是主键，不在这里改（改名等于新建一份）。

        **只有内容字段变了才刷 `updated_at` / `seq`**（见 `CONTENT_FIELDS`）：
        在「查看配置」里只改配置快照不该让这份配置看起来"刚更新过"，
        也不该把它顶到列表最前面。代码 / 注入规则变了才算真的更新。
        """
        doc = {key: payload[key]
               for key in ('name', *CONFIG_FIELDS, 'code_list', 'code_detail',
                           'compose_list', 'compose_detail',
                           'note', 'tags', 'enabled', 'interval')
               if key in payload}
        for key in (*CONFIG_FIELDS, 'compose_list', 'compose_detail'):
            if key in doc:
                doc[key] = self.json_obj(doc[key])
        for key in CONFIG_FIELDS:
            if isinstance(doc.get(key), dict):
                doc[key] = _full_config_json(doc[key], base_url,
                                             kind=_kind_of(key))
        if not doc:
            return False
        es = get_client()
        old_res = es.get(index=INDEX_CODES, id=str(code_id), _source=['enabled', 'interval',
                                                                     'next_run_at', 'last_run_at'],
                         ignore=[404])
        old_src = (old_res.get('_source') or {}) if old_res.get('found') else {}
        doc.update(self._schedule_fields(old_src, doc))
        if any(key in doc for key in CONTENT_FIELDS):
            doc['updated_at'] = now()
            doc['seq'] = seq()
        self.replace_fields(code_id, doc)
        return True

    def delete_code(self, code_id: str) -> bool:
        """删配置，连带删它采到的数据（sf_data_raw 按 code_id 清）。"""
        es = get_client()
        es.delete(index=INDEX_CODES, id=str(code_id), ignore=[404], refresh=True)
        self.delete_code_data(code_id)
        return True

    def delete_code_data(self, code_id: str) -> dict[str, int]:
        """只清这份配置采到的数据，配置本身留着（代码 / 配置信息不动）。

        「删数据」和「删全部」的区别就在这：前者清完还能拿同一份代码重新跑，
        返回删掉的条数，前端好如实告诉用户删了多少。
        """
        es = get_client()
        must = [{'term': {'code_id': str(code_id)}}]
        # 删之前先各数一次：delete_by_query 只回总数，前端要分开显示「列表 / 详情」
        counts = {}
        for field, key in (('payload_list', 'lists'), ('payload_detail', 'details')):
            counts[key] = int(es.count(index=INDEX_DATA, body={'query': {'bool': {'must': [
                *must, {'exists': {'field': field}}]}}})['count'])
        res = es.delete_by_query(index=INDEX_DATA, refresh=True, ignore=[404],
                                 body={'query': {'bool': {'must': must}}})
        counts['deleted'] = int(res.get('deleted', 0) or 0)
        return counts

    # ------------------------------------------------------------ 导出 / 导入

    # 导出文件里除 `name` / 时间以外的列（顺序就是 CSV 的列序，文档按它写）
    EXPORT_FIELDS = ('config_list', 'config_detail', 'code_list', 'code_detail',
                     'compose_list', 'compose_detail', 'note', 'tags', 'enabled',
                     'interval', 'next_run_at')

    def export_codes(self, ids: list[str] | None = None) -> list[dict]:
        """配置（**含代码正文**），给「配置信息 → 导出」。

        `list_codes()` 刻意不取 `code_*`（一份几十 KB，一页 50 份就是几 MB），
        所以这里单独扫一遍：用 `helpers.scan` 而不是 `from + size`，
        配置上百份也不会撞 1 万条上限。

        `ids` 为空 = 导出全部（脚本/命令行用）；给了就只导这几份（页面上的多选）。
        返回按 `seq` 升序 = 创建顺序。导出的行序就是导入后的行序（导入按行重排 seq）。
        """
        query: dict[str, Any] = {'query': {'match_all': {}}}
        if ids:
            query = {'query': {'terms': {'_id': list(ids)}}}
        rows = [{'id': hit['_id'], **(hit.get('_source') or {})}
                for hit in helpers.scan(get_client(), index=INDEX_CODES,
                                        query=query, size=200)]
        rows.sort(key=lambda row: row.get('seq') or 0)
        return rows

    def code_exists(self, name: str) -> bool:
        """这个名称是否已经有一份配置。导入的 dry-run 用它区分「新建 / 覆盖」。"""
        return bool(get_client().exists(index=INDEX_CODES, id=code_id_of(str(name).strip())))

    def import_code(self, doc: dict[str, Any]) -> tuple[str, bool]:
        """导入一份配置：按名称 upsert，**整份覆盖**（文件里的值说了算）。

        和 `save_code()` 的两处区别，都是「恢复现场」这个用途要求的：

        - 接受 `created_at` / `updated_at`（来自导出文件），能恢复原来的时间；
          `seq` 仍然重新分配（按文件行序），否则恢复完列表顺序是乱的；
        - **不是部分更新**：导出文件就是这份配置的全貌，缺的字段要写成空值，
          否则会留上一轮导入/手改的残留。

        覆盖是故意的：这个功能存在的理由就是「清了 ES 再导回来」。
        """
        name = str(doc.get('name') or '').strip()
        code_id = code_id_of(name)
        fields: dict[str, Any] = {}
        for key in (*CONFIG_FIELDS, *self.EXPORT_FIELDS):
            if key not in doc:
                continue
            value = doc[key]
            if key in (*CONFIG_FIELDS, 'compose_list', 'compose_detail'):
                value = self.json_obj(value)
            elif key == 'tags':
                value = [str(tag) for tag in value] if isinstance(value, list) else []
            elif key == 'interval':
                value = int(value) if str(value).strip() else COLLECT_INTERVAL_DEFAULT
            elif key == 'next_run_at':
                value = int(value) if str(value).strip() else 0
            fields[key] = value
        ts = now()
        full = {'name': name, 'config_list': {}, 'config_detail': {},
                'code_list': '', 'code_detail': '',
                'compose_list': {}, 'compose_detail': {},
                'note': '', 'tags': [], 'enabled': False,
                'interval': COLLECT_INTERVAL_DEFAULT, 'next_run_at': 0,
                **fields,
                'created_at': _time_or(doc.get('created_at'), ts),
                'updated_at': _time_or(doc.get('updated_at'), ts),
                'seq': seq()}
        es = get_client()
        created = not es.exists(index=INDEX_CODES, id=code_id)
        es.index(index=INDEX_CODES, id=code_id, document=full, refresh=True)
        return code_id, created

    # ------------------------------------------------------------ 采集数据

    def list_data(self, code_id: str | None = None, keyword: str = '',
                  limit: int = 100, offset: int = 0,
                  detail_status: str = '', date: str = '',
                  handled: str = '', abnormal: str = '',
                  publish_date: str = '', detail_date: str = '') -> dict:
        """采集数据：一条 url 一行，列表和详情都在同一条文档里。

        `handled` 可筛 `'1'`（已处理）/ `'0'`（未处理，含字段缺失的老文档）；
        `abnormal='1'` 只筛「已处理且 detail_status != 'ok.'」（和 stats.abnormal 同口径）。
        `detail_status` 是对 `detail_status` 的**精确匹配**（如 `ok.` / `skip:domain`）。
        `date` 是 `YYYY-MM-DD`，按 `created_at`（列表首次入库）前缀匹配（= 页面的「入库时间」）；
        `publish_date` 是 `YYYY-MM-DD`，按 `payload_list.date_ts` 当天范围匹配（= 页面的「发布时间」，
        按本机时区取 00:00 ~ 次日 00:00 的毫秒区间；格式不对抛 `ValueError`）。
        `detail_date` 是 `YYYY-MM-DD`，按 `detail_at`（详情处理时间）前缀匹配（趋势图「详情入库」节点跳转用）。

        `keyword`：标题模糊匹配（列表/详情字段都搜）；URL 和 `_id` 精确匹配（整串相等才命中）。

        **默认按 `payload_list.date_ts` 降序**（站点发布时间，最新在前；没有日期的
        `date_ts=0`/缺失排最后），同时间再按 `created_at` 降序、`url` 升序兜底保证分页稳定。
        `seq` 已不再写入 sf_data_raw（只保留在 sf_codes 里）。
        """
        es = get_client()
        must: list[dict] = []
        if code_id:
            must.append({'term': {'code_id': code_id}})
        if date:
            must.append({'prefix': {'created_at': date}})
        if publish_date:
            try:
                day_start = datetime.strptime(publish_date, '%Y-%m-%d')
            except ValueError as exc:
                raise ValueError(f'publish_date 格式应为 YYYY-MM-DD：{publish_date!r}') from exc
            start_ms = int(day_start.timestamp() * 1000)
            end_ms = int((day_start + timedelta(days=1)).timestamp() * 1000)
            must.append({'range': {'payload_list.date_ts': {
                'gte': start_ms, 'lt': end_ms}}})
        if detail_date:
            try:
                datetime.strptime(detail_date, '%Y-%m-%d')
            except ValueError as exc:
                raise ValueError(f'detail_date 格式应为 YYYY-MM-DD：{detail_date!r}') from exc
            must.append({'prefix': {'detail_at': detail_date}})
        if handled == '1':
            must.append({'term': {'is_detail_handled': True}})
        elif handled == '0':
            must.append({'bool': {'should': [
                {'term': {'is_detail_handled': False}},
                {'bool': {'must_not': {'exists': {'field': 'is_detail_handled'}}}},
            ], 'minimum_should_match': 1}})
        if abnormal == '1':
            must.append({'bool': {
                'filter': [{'term': {'is_detail_handled': True}}],
                'must_not': [{'term': {'detail_status': 'ok.'}}],
            }})
        if detail_status:
            must.append({'term': {'detail_status': detail_status}})
        if keyword:
            # 标题模糊（包含即命中，大小写不敏感）；URL / _id 精确（整串相等）
            like = {'value': f'*{keyword}*', 'case_insensitive': True}
            must.append({'bool': {'should': [
                {'wildcard': {'payload_list.fields.title': like}},
                {'wildcard': {'payload_detail.fields.title': like}},
                {'term': {'payload_list.fields.url': keyword}},
                {'term': {'payload_detail.fields.url': keyword}},
                {'ids': {'values': [keyword]}},
            ], 'minimum_should_match': 1}})
        body = {
            'query': {'bool': {'must': must}} if must else {'match_all': {}},
            'sort': [
                {'payload_list.date_ts': {'order': 'desc', 'missing': '_last'}},
                {'created_at': {'order': 'desc', 'missing': '_last'}},
                {'payload_list.fields.url': {'order': 'asc', 'missing': '_last'}},
            ],
            'from': int(offset), 'size': int(limit),
            # 顶栏统计（和当前筛选条件同一套 query）：已处理 / 未处理 / ok. / 异常
            'aggs': {
                'handled': {'filter': {'term': {'is_detail_handled': True}}},
                'ok': {'filter': {'bool': {'filter': [
                    {'term': {'is_detail_handled': True}},
                    {'term': {'detail_status': 'ok.'}},
                ]}}},
                'abnormal': {'filter': {'bool': {
                    'filter': [{'term': {'is_detail_handled': True}}],
                    'must_not': [{'term': {'detail_status': 'ok.'}}],
                }}},
            },
        }
        res = es.search(index=INDEX_DATA, body=body)
        names = self._code_names([h['_source'].get('code_id') for h in res['hits']['hits']
                                  if not h['_source'].get('code_name')])
        items = []
        for hit in res['hits']['hits']:
            items.append(self._row(hit['_id'], hit['_source'], names))
        total = int(res['hits']['total']['value'])
        aggs = res.get('aggregations') or {}
        handled_n = int((aggs.get('handled') or {}).get('doc_count') or 0)
        stats = {
            'total': total,
            'handled': handled_n,
            'unhandled': max(0, total - handled_n),
            'ok': int((aggs.get('ok') or {}).get('doc_count') or 0),
            'abnormal': int((aggs.get('abnormal') or {}).get('doc_count') or 0),
        }
        return {'items': items, 'total': total, 'limit': int(limit), 'offset': int(offset),
                'stats': stats}

    @staticmethod
    def _row(_id: str, src: dict, names: dict | None = None) -> dict:
        """一条文档 → 前端一行。url/date 列表优先；title 详情优先（详情里的标题通常更完整），没有就用列表。"""
        list_payload = src.get('payload_list') or {}
        detail_payload = src.get('payload_detail') or {}
        list_fields = _fields_of(list_payload)
        detail_fields = _fields_of(detail_payload)
        names = names if names is not None else {}
        return {
            'id': str(_id),
            'code_id': src.get('code_id'),
            'code_name': (src.get('code_name') or names.get(src.get('code_id'), '')
                          or store._code_name(src.get('code_id'))),
            'title': detail_fields.get('title') or list_fields.get('title') or '',
            'url': list_fields.get('url') or detail_fields.get('url') or '',
            # 发布时间（页面上的「发布时间」列）：这是站点自己的时间，不是入库时间
            'date': list_fields.get('date') or detail_fields.get('date') or '',
            # 排序用毫秒时间戳（0 = 没日期）；默认列表就是按它降序排的
            'date_ts': int(list_payload.get('date_ts') or 0),
            'has_list': 1 if list_payload else 0,
            'has_detail': 1 if detail_payload else 0,
            # 详情处理状态（2026-12-16）：handled=是否被 save_detail 处理过；status=处理结果码
            'is_detail_handled': bool(src.get('is_detail_handled', False)),
            'detail_status': src.get('detail_status', '') or '',
            'detail_at': src.get('detail_at', ''),
            'created_at': src.get('created_at', ''),
            'updated_at': src.get('updated_at', ''),
            # 不把 payload 整段塞进行列表：一条 config 就 1KB+，一页 100 行就是几百 KB。
            # 「查看」弹窗会单独取 /api/data/{id}/doc 的原文。
        }

    def get_data(self, data_id: str) -> dict | None:
        """单条（编辑器详情运行页要知道采哪个 url 时用）。

        除了原始字段，还补三个派生值：`url`（列表优先）/ `title`（详情优先，没有就用列表）/
        `has_detail`。前端和编辑器都直接用这几个，不用自己往下挖 payload。
        """
        raw = self.get_raw(INDEX_DATA, data_id)
        if not raw.get('found'):
            return None
        src = dict(raw['source'])
        src['id'] = str(data_id)
        list_fields = _fields_of(src.get('payload_list'))
        detail_fields = _fields_of(src.get('payload_detail'))
        fields = list_fields or detail_fields
        src['title'] = detail_fields.get('title') or list_fields.get('title') or ''
        src['url'] = fields.get('url') or ''
        src['has_detail'] = 1 if src.get('payload_detail') else 0
        src['code_name'] = src.get('code_name') or self._code_name(src.get('code_id'))
        return src

    def set_detail_status(self, data_id: str,
                          is_detail_handled: bool | None = None,
                          detail_status: str | None = None) -> dict | None:
        """手动改某条的详情处理状态（接口用；正常流程由 `save_detail` 写）。

        - 只改传进来的字段：`is_detail_handled`（bool）/ `detail_status`（字符串）；
        - 传了 `is_detail_handled=False` 表示重置为「未处理」：顺带清空 `detail_status` / `detail_at`，
          方便重跑；给 `is_detail_handled=True` 或给了 `detail_status` 时记 `detail_at=now`。
        """
        doc: dict[str, Any] = {}
        if is_detail_handled is not None:
            doc['is_detail_handled'] = bool(is_detail_handled)
        if detail_status is not None:
            doc['detail_status'] = str(detail_status)
        if is_detail_handled is False:
            doc['detail_status'] = ''
            doc['detail_at'] = ''
        elif doc:
            doc['detail_at'] = now()
        if doc:
            get_client().update(index=INDEX_DATA, id=str(data_id), doc=doc, refresh=True)
        return self.get_data(data_id)

    # ------------------------------------------------------------ snippets

    @staticmethod
    def _snippet_row(hit: dict, with_content: bool = False) -> dict:
        """ES 命中 / 单条文档 → 接口返回的行（`_id` 原样带上，不做业务主键）。"""
        src = hit.get('_source') or {}
        row = {
            'id': str(hit.get('_id', '')),
            'title': src.get('title', ''),
            'note': src.get('note', ''),
            'tags': src.get('tags') or [],
            'lang': src.get('lang', 'python'),
            'created_at': src.get('created_at', ''),
            'updated_at': src.get('updated_at', ''),
        }
        if with_content:
            row['content'] = src.get('content', '')
        return row

    @staticmethod
    def _snippet_doc(data: dict[str, Any], created_at: str, updated_at: str) -> dict:
        return {
            'title': str(data.get('title') or '').strip(),
            'content': str(data.get('content') or ''),
            'note': str(data.get('note') or ''),
            'tags': list(data.get('tags') or []),
            'lang': str(data.get('lang') or 'python'),
            'created_at': created_at,
            'updated_at': updated_at,
        }

    def list_snippets(self, keyword: str = '', tag: str = '',
                      limit: int = 50, offset: int = 0) -> dict:
        """片段列表：不返回 code 正文（`content`），点开某条再取详情。"""
        es = get_client()
        must: list[dict] = []
        if keyword:
            must.append({'bool': {'should': [
                {'wildcard': {'title.keyword': {
                    'value': f'*{keyword}*', 'case_insensitive': True}}},
                {'match': {'note': keyword}},
                {'term': {'tags': keyword}},
            ], 'minimum_should_match': 1}})
        if tag:
            must.append({'term': {'tags': tag}})
        body = {
            'query': {'bool': {'must': must}} if must else {'match_all': {}},
            'sort': [{'updated_at': {'order': 'desc'}}, {'created_at': {'order': 'desc'}}],
            'from': int(offset), 'size': int(limit),
            '_source': {'excludes': ['content']},
        }
        res = es.search(index=INDEX_SNIPPETS, body=body)
        rows = [self._snippet_row(h) for h in res['hits']['hits']]
        # 所有标签（忽略当前筛选）：页面拿来做筛选下拉
        try:
            agg = es.search(index=INDEX_SNIPPETS, body={
                'size': 0, 'aggs': {'tags': {'terms': {'field': 'tags', 'size': 500}}}})
            tags = [b['key'] for b in agg['aggregations']['tags']['buckets']]
        except Exception:  # noqa: BLE001  聚合失败不影响列表
            tags = []
        return {'items': rows, 'total': res['hits']['total']['value'],
                'limit': int(limit), 'offset': int(offset), 'tags': tags}

    def get_snippet(self, snippet_id: str) -> dict | None:
        res = get_client().get(index=INDEX_SNIPPETS, id=str(snippet_id), ignore=[404])
        if not res.get('found'):
            return None
        return self._snippet_row(res, with_content=True)

    def create_snippet(self, data: dict[str, Any]) -> str:
        ts = now()
        res = get_client().index(index=INDEX_SNIPPETS,
                                 document=self._snippet_doc(data, ts, ts), refresh=True)
        return str(res['_id'])

    def update_snippet(self, snippet_id: str, data: dict[str, Any]) -> dict | None:
        es = get_client()
        old = es.get(index=INDEX_SNIPPETS, id=str(snippet_id), ignore=[404])
        if not old.get('found'):
            return None
        created = (old.get('_source') or {}).get('created_at') or now()
        es.index(index=INDEX_SNIPPETS, id=str(snippet_id),
                 document=self._snippet_doc(data, created, now()), refresh=True)
        return self.get_snippet(snippet_id)

    def delete_snippet(self, snippet_id: str) -> bool:
        es = get_client()
        if not es.exists(index=INDEX_SNIPPETS, id=str(snippet_id)):
            return False
        es.delete(index=INDEX_SNIPPETS, id=str(snippet_id), refresh=True)
        return True

    def export_snippets(self) -> list[dict]:
        """导出全部片段：只带 5 个内容字段（不导出 ES 自动 `_id`，便于分享/迁移）。"""
        rows: list[dict] = []
        for hit in helpers.scan(get_client(), index=INDEX_SNIPPETS, size=200):
            src = hit.get('_source') or {}
            rows.append({'title': src.get('title', ''),
                         'note': src.get('note', ''),
                         'tags': src.get('tags') or [],
                         'lang': src.get('lang', 'python'),
                         'content': src.get('content', '')})
        return rows

    def import_snippets(self, items: list[dict]) -> int:
        """批量新增（每条由 ES 自动生成 `_id`，同名不合并）。返回写入条数。"""
        es = get_client()
        ts = now()
        for item in items:
            es.index(index=INDEX_SNIPPETS,
                     document=self._snippet_doc(item, ts, ts), refresh=False)
        es.indices.refresh(index=INDEX_SNIPPETS)
        return len(items)

    # ------------------------------------------------------------ auth（请求授权库）

    @staticmethod
    def _auth_row(hit: dict, with_content: bool = False) -> dict:
        """ES 命中 / 单条文档 → 接口返回的行（`_id` 原样带上）。"""
        src = hit.get('_source') or {}
        row = {
            'id': str(hit.get('_id', '')),
            'name': src.get('name', ''),
            'is_valid': bool(src.get('is_valid', True)),
            'created_at': src.get('created_at', ''),
            'updated_at': src.get('updated_at', ''),
        }
        if with_content:
            row['content'] = src.get('content', '')
        return row

    @staticmethod
    def _auth_doc(data: dict[str, Any], created_at: str, updated_at: str) -> dict:
        return {
            'name': str(data.get('name') or '').strip(),
            'content': str(data.get('content') or ''),
            'is_valid': bool(data.get('is_valid', True)),
            'created_at': created_at,
            'updated_at': updated_at,
        }

    def list_auths(self, keyword: str = '', limit: int = 50, offset: int = 0) -> dict:
        """请求授权列表：不返回 content（点开某条再取），按 updated_at 降序。"""
        es = get_client()
        must: list[dict] = []
        if keyword:
            must.append({'wildcard': {'name': {
                'value': f'*{keyword}*', 'case_insensitive': True}}})
        body = {
            'query': {'bool': {'must': must}} if must else {'match_all': {}},
            'sort': [{'updated_at': {'order': 'desc'}}, {'created_at': {'order': 'desc'}}],
            'from': int(offset), 'size': int(limit),
            '_source': {'excludes': ['content']},
        }
        res = es.search(index=INDEX_AUTH, body=body)
        rows = [self._auth_row(h) for h in res['hits']['hits']]
        return {'items': rows, 'total': res['hits']['total']['value'],
                'limit': int(limit), 'offset': int(offset)}

    def get_auth(self, auth_id: str) -> dict | None:
        res = get_client().get(index=INDEX_AUTH, id=str(auth_id), ignore=[404])
        if not res.get('found'):
            return None
        return self._auth_row(res, with_content=True)

    def create_auth(self, data: dict[str, Any]) -> str:
        ts = now()
        res = get_client().index(index=INDEX_AUTH,
                                 document=self._auth_doc(data, ts, ts), refresh=True)
        return str(res['_id'])

    def update_auth(self, auth_id: str, data: dict[str, Any]) -> dict | None:
        es = get_client()
        old = es.get(index=INDEX_AUTH, id=str(auth_id), ignore=[404])
        if not old.get('found'):
            return None
        created = (old.get('_source') or {}).get('created_at') or now()
        es.index(index=INDEX_AUTH, id=str(auth_id),
                 document=self._auth_doc(data, created, now()), refresh=True)
        return self.get_auth(auth_id)

    def delete_auth(self, auth_id: str) -> bool:
        es = get_client()
        if not es.exists(index=INDEX_AUTH, id=str(auth_id)):
            return False
        es.delete(index=INDEX_AUTH, id=str(auth_id), refresh=True)
        return True

    def export_auths(self) -> list[dict]:
        """导出全部请求授权：name / content / is_valid（不带自动 _id）。"""
        rows: list[dict] = []
        for hit in helpers.scan(get_client(), index=INDEX_AUTH, size=200):
            src = hit.get('_source') or {}
            rows.append({
                'name': src.get('name', ''),
                'content': src.get('content', ''),
                'is_valid': bool(src.get('is_valid', True)),
            })
        return rows

    def import_auths(self, items: list[dict]) -> int:
        """批量新增（逐条自动生成 _id，同名不合并）。返回写入条数。"""
        es = get_client()
        ts = now()
        for item in items:
            es.index(index=INDEX_AUTH,
                     document=self._auth_doc(item, ts, ts), refresh=False)
        es.indices.refresh(index=INDEX_AUTH)
        return len(items)

    # ------------------------------------------------------------ 采集趋势

    def daily_trends(self, end: str = '', days: int = 30) -> dict:
        """近 N 天的采集趋势（首页「采集趋势」用）：按天统计新增配置 / 列表入库 / 详情入库 / 每日发布。

        - 配置新增：`sf_codes.created_at` 按天计数；
        - 列表入库：`sf_data_raw` 里带 `payload_list` 的文档，按 `created_at`（列表入库时间）；
        - 详情入库：`sf_data_raw` 里带 `payload_detail` 且 `is_detail_handled=true` 的文档，按 `detail_at`；
        - 每日发布：`sf_data_raw` 里带 `payload_list` 且 `date_ts > 0` 的文档，按 `payload_list.date_ts`
          落在哪一天（本机时区，和「发布时间」筛选同一口径）。

        时间都是本项目存的 `YYYY-MM-DD HH:MM:SS` 字符串（keyword），所以用 keyword 的字典序 range
        圈出 `[start, end+1天)`，再用 terms script 取前 10 位日期做桶（跟区间过滤一致）。
        `end` 空 = 今天；格式不对抛 `ValueError`（接口转 400）；`days` 夹在 1~90。
        """
        es = get_client()
        days = max(1, min(int(days or 30), 90))
        if end:
            try:
                end_date = datetime.strptime(str(end).strip(), '%Y-%m-%d').date()
            except ValueError:
                raise ValueError('end 日期格式应为 YYYY-MM-DD') from None
        else:
            end_date = datetime.now().date()
        start_date = end_date - timedelta(days=days - 1)
        lo = start_date.strftime('%Y-%m-%d')
        hi = (end_date + timedelta(days=1)).strftime('%Y-%m-%d')
        dates = [(start_date + timedelta(days=i)).strftime('%Y-%m-%d')
                 for i in range(days)]

        def _by_day(index: str, field: str,
                     extra: list[dict[str, Any]] | None = None) -> dict[str, int]:
            filters: list[dict[str, Any]] = [
                {'range': {field: {'gte': lo, 'lt': hi}}},
                *(extra or []),
            ]
            res = es.search(index=index, body={
                'size': 0,
                'query': {'bool': {'filter': filters}},
                'aggs': {'by_day': {'terms': {
                    'script': {'source': f"doc['{field}'].value.substring(0, 10)",
                               'lang': 'painless'},
                    'size': days + 5,
                }}},
            })
            return {str(b['key']): int(b['doc_count'])
                    for b in res['aggregations']['by_day']['buckets']}

        configs = _by_day(INDEX_CODES, 'created_at')
        lists = _by_day(INDEX_DATA, 'created_at',
                        [{'exists': {'field': 'payload_list'}}])
        details = _by_day(INDEX_DATA, 'detail_at',
                          [{'exists': {'field': 'payload_detail'}},
                           {'term': {'is_detail_handled': True}}])

        # 每日发布：date_ts 是 13 位毫秒时间戳，按本机时区的每天 [00:00, 次日 00:00) 分段
        pub_ranges: dict[str, dict[str, int]] = {}
        for d in dates:
            day_start = datetime.strptime(d, '%Y-%m-%d')
            pub_ranges[d] = {
                'gte': int(day_start.timestamp() * 1000),
                'lt': int((day_start + timedelta(days=1)).timestamp() * 1000),
            }
        first_ms = pub_ranges[dates[0]]['gte']
        last_ms = pub_ranges[dates[-1]]['lt']
        pres = es.search(index=INDEX_DATA, body={
            'size': 0,
            'query': {'bool': {'filter': [
                {'exists': {'field': 'payload_list'}},
                {'range': {'payload_list.date_ts': {'gte': first_ms, 'lt': last_ms}}},
            ]}},
            'aggs': {'by_day': {'filters': {'filters': {
                d: {'range': {'payload_list.date_ts': rng}}
                for d, rng in pub_ranges.items()
            }}}},
        })
        pub_buckets = pres['aggregations']['by_day']['buckets']
        out_pub = [int((pub_buckets.get(d) or {}).get('doc_count') or 0) for d in dates]

        out_cfg = [configs.get(d, 0) for d in dates]
        out_list = [lists.get(d, 0) for d in dates]
        out_detail = [details.get(d, 0) for d in dates]
        return {
            'end': end_date.strftime('%Y-%m-%d'),
            'days': days,
            'dates': dates,
            'configs': out_cfg,
            'lists': out_list,
            'details': out_detail,
            'publishes': out_pub,
            'totals': {
                'configs': sum(out_cfg),
                'lists': sum(out_list),
                'details': sum(out_detail),
                'publishes': sum(out_pub),
            },
        }

    # ------------------------------------------------------------ 公共

    def counts(self) -> dict:
        es = get_client()
        def _has(field: str) -> int:
            return int(es.count(index=INDEX_DATA,
                                body={'query': {'exists': {'field': field}}})['count'])
        return {
            'codes': es.count(index=INDEX_CODES)['count'],
            'lists': _has('payload_list'),
            'details': _has('payload_detail'),
            # 一条 url 一行：这是「采集数据」tab 里看到的行数
            'rows': es.count(index=INDEX_DATA)['count'],
        }

    @staticmethod
    def _code_name(code_id: str | None) -> str:
        if not code_id:
            return ''
        row = store.get_code(code_id)
        return (row or {}).get('name', '')

    @staticmethod
    def _code_names(code_ids: list) -> dict:
        """一次查回一批 code_id → name，避免每行 get 一次（N+1 次往返）。"""
        ids = sorted({cid for cid in code_ids if cid})
        if not ids:
            return {}
        res = get_client().search(index=INDEX_CODES, body={
            'size': len(ids),
            'query': {'ids': {'values': ids}},
            '_source': ['name'],
        })
        return {h['_id']: h['_source'].get('name', '') for h in res['hits']['hits']}


store = CodeStore()
