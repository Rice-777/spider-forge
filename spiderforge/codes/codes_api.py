# -*- coding: utf-8 -*-
# -------------------------------------------------
# File:          codes_api.py
# IDE:           PyCharm
# Description:   配置信息接口：列表 / 按名称保存（JSON 或纯代码 body）/ 取一条 / 更新 / 删除
# Author:        Rice
# date:          2026/11/13
# -------------------------------------------------
"""配置信息接口。

**名称就是主键**：`sf_codes._id = sha256(名称)`，所以

- 同一个名称反复保存 = 更新那一份，不会堆出重复配置；
- 列表代码、详情代码各存一次也落到同一行（部分更新，互不覆盖）。

`POST /api/codes` 是唯一写入口，两种调用方式：

- 页面（首页「配置信息」、测试页「保存到配置」）：`application/json`；
- 脚本 / AI：body 直接给 .py 内容，元信息走 query。例：

      curl -X POST "http://127.0.0.1:5555/api/codes?name=某站列表" \\
           -H "Content-Type: text/plain" --data-binary @spider.py

  （端口以 `config.PORT` 为准，默认 5555；这里写具体值只是为了让示例能直接粘。）

  `?kind=detail` 时 body 会落到 `code_detail`。

落库语义：写配置只有两条路 —— 编辑页（含裸 `/editor`，粘贴代码跑通后点「保存到配置」，
走本接口）和「导入」（CSV 恢复，走 `/import`，直接写库）。可视化生成的代码不直接从这里进，
要先跳编辑页试跑。脚本/AI 也可以直接 `POST`，视为「代码已自测过」。
"""
from __future__ import annotations

import csv
import io
import json
from datetime import datetime
from typing import Literal

from fastapi import APIRouter, HTTPException, Query, Request, Response

import paging
from codes.codes_class import CodeIn, check_interval, check_name, normalize_body
from store import store
from store.store_class import config_from_code

codes_router = APIRouter(prefix='/api/codes', tags=['codes'])

# ---------------------------------------------------------------- 导出 / 导入
# CSV 的列序就是契约：导入时**逐列比对表头**，对不上直接拒（"必须是导出的格式"）。
# 加一列 = 改这几个常量 + 文档，旧文件会被拒 —— 这是故意的：
# 半解析的导入比干脆拒绝更危险（会悄悄把配置写成空值）。
FORMAT_VERSION = 'spiderforge-codes/2'
LEGACY_FORMAT_VERSION = 'spiderforge-codes/1'
EXPORT_COLUMNS = ('format_version', 'name', 'enabled', 'tags', 'note',
                  'interval', 'next_run_at',
                  'code_list', 'code_detail', 'compose_list', 'compose_detail',
                  'config_list', 'config_detail', 'created_at', 'updated_at')
# 旧版导出格式（没有 interval / next_run_at）：仍接受导入，缺省按 interval=3600、next_run_at=0
LEGACY_V1_COLUMNS = ('format_version', 'name', 'enabled', 'tags', 'note',
                     'code_list', 'code_detail', 'compose_list', 'compose_detail',
                     'config_list', 'config_detail', 'created_at', 'updated_at')
# 一份配置的代码几 KB，几百份也就几 MB；上限拦的是"误传了个大文件"
MAX_IMPORT_BYTES = 8 * 1024 * 1024
# 导出上限：和页面上「每页最多 100」对齐（多选只在当前页内有效）
EXPORT_MAX = 100
# 这些列在 CSV 里是 JSON 文本，读回来必须是对象/数组
JSON_OBJECT_COLUMNS = ('compose_list', 'compose_detail', 'config_list', 'config_detail')

# 可写字段（kind 是 POST 的便捷字段，不写库；next_run_at 由后端维护，不接受外部写）
EDITABLE = ('name', 'config_list', 'config_detail', 'code_list', 'code_detail',
            'compose_list', 'compose_detail',
            'note', 'tags', 'enabled', 'interval')

# 已改名的旧字段：读到就 400，别让 pydantic 静默丢掉（"保存成功但配置没存"最难查）
RENAMED = {'config_json': 'config_list / config_detail'}

# 手动解析 body 以后 /docs 拿不到入参结构，这里显式声明一份给调用方看
_CODE_BODY = {
    'requestBody': {
        'required': True,
        'content': {
            'application/json': {
                'schema': {
                    'type': 'object',
                    'properties': {
                        'name': {'type': 'string',
                                 'description': '配置名称，同时是唯一标识：同名即覆盖同一份'},
                        'code_list': {'type': 'string', 'description': '列表页代码（原始，未注入）'},
                        'code_detail': {'type': 'string', 'description': '详情页代码（原始，未注入）'},
                        'compose_list': {'type': 'string',
                                         'description': '列表的注入规则（CstComposer 配置的 JSON 文本）'},
                        'compose_detail': {'type': 'string',
                                           'description': '详情的注入规则（同上）'},
                        'config_list': {'type': 'string',
                                        'description': '列表页的完整配置（生成页「完整配置」那份，JSON 文本）'},
                        'config_detail': {'type': 'string',
                                          'description': '详情页的完整配置（同上）'},
                        'interval': {'type': 'integer', 'minimum': 60, 'maximum': 2592000,
                                     'description': '采集间隔（秒），默认 3600，最小 60'},
                        'kind': {'type': 'string', 'enum': ['list', 'detail'],
                                 'description': '便捷字段：kind=detail 时把 body 的代码当作详情代码'},
                    },
                    'required': ['name'],
                },
                'example': {'name': '某站列表采集', 'code_list': "print('hello')"},
            },
            'text/plain': {
                'schema': {'type': 'string'},
                'example': "print('整段 .py 内容直接当代码')",
            },
        },
    }
}


def _payload(item: CodeIn) -> dict:
    return {key: value for key in EDITABLE
            if (value := getattr(item, key)) is not None}


def _fill_config_from_code(payload: dict, *, strict: bool,
                           allow_no_config: bool = False,
                           existing: dict | None = None) -> None:
    """把代码里的 `CONFIG` 补进 `config_list` / `config_detail`。

    取出来的只是「精简 CONFIG」（等于默认值的键不会写出来），
    落库时仍由 store 走一遍 `_full_config_json`（内部 `generate(full=True)`）
    补成**完整配置** —— 库里 `config_*` 的定位就是「生成页『完整配置』那份」。

    strict=True（POST）：取不到 CONFIG 就 400。不能让「config 悄悄存成 {}」进库 ——
        那正是「库里看不出这份代码怎么配的」的根源。
    strict=False（PUT）：取不到就跳过。已有的配置改一行代码就存不回去，太糙。
    existing=库里那一行：库里已经有配置就跳过 —— 「来路」记的是当初怎么配出来的，
        不能因为之后手改了代码里的 CONFIG 就把它冲掉（要冲掉是另一件事，得显式传）。
    """
    for kind in ('list', 'detail'):
        field = f'config_{kind}'
        code = (payload.get(f'code_{kind}') or '').strip()
        if not code or payload.get(field):
            continue                      # 没给代码，或调用方已显式给了配置
        if existing and existing.get(field):
            continue                      # 库里已有：保持原样，不重新推断
        try:
            cfg = config_from_code(code)
        except SyntaxError as exc:
            raise ValueError(f'code_{kind} 有语法错误（第 {exc.lineno} 行：{exc.msg}），'
                             '无法解析 CONFIG') from exc
        except ValueError as exc:
            if strict and not allow_no_config:
                raise ValueError(
                    f'code_{kind} 里的 {exc}。三种解法：\n'
                    f'  1) 把 CONFIG 写成纯字面量，或只用前面定义好的简单变量\n'
                    f'  2) 显式传 config_{kind}\n'
                    f'  3) 传 allow_no_config=true 仅保存代码（config_{kind} 会留空）') from exc
            continue
        if cfg is None:
            if strict and not allow_no_config:
                raise ValueError(
                    f'code_{kind} 里没有找到 CONFIG，无法推断配置。三种解法：\n'
                    f'  1) 在代码里补上 CONFIG = {{...}}\n'
                    f'  2) 显式传 config_{kind}\n'
                    f'  3) 传 allow_no_config=true 强制保存（config_{kind} 会留空）')
            continue
        payload[f'config_{kind}'] = cfg


def _base_url(request: Request) -> str:
    """当前服务的根地址：`/demo` 这种站内相对地址按它展开成绝对地址再落库。"""
    return str(request.base_url).rstrip('/')


@codes_router.get('', summary='配置列表')
async def list_codes(q: str = '', tag: str = '', date: str = '',
                     date_field: Literal['created_at', 'updated_at', 'last_run_at'] = 'created_at',
                     limit: int = Query(paging.LIMIT_DEFAULT, ge=1, le=paging.LIMIT_MAX),
                     offset: int = Query(0, ge=0)) -> dict:
    paging.window(limit, offset, '配置列表')
    try:
        return store.list_codes(q, limit, offset, tag, date, date_field)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@codes_router.post('', summary='按名称保存配置（JSON 或纯代码 body，同名即覆盖）',
                   openapi_extra=_CODE_BODY)
async def save_code(request: Request) -> dict:
    try:
        item = normalize_body(await request.body(),
                              request.headers.get('content-type') or '',
                              dict(request.query_params))
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc

    payload = _payload(item)
    try:
        name = check_name(payload.get('name') or '')
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    payload['name'] = name
    if not (payload.get('code_list') or '').strip() \
            and not (payload.get('code_detail') or '').strip():
        raise HTTPException(400, '至少提供 code_list 或 code_detail')

    try:
        _fill_config_from_code(payload, strict=True,
                               allow_no_config=bool(item.allow_no_config))
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc

    code_id, created = store.save_code(payload, _base_url(request))
    return {'id': code_id, 'created': created, 'item': store.get_code(code_id)}


@codes_router.get('/exists', summary='按名称查是否已有同名配置（保存前提醒用）')
async def code_exists(name: str) -> dict:
    try:
        text = check_name(name)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    row = store.find_by_name(text)
    if not row:
        return {'name': text, 'id': store.code_id_of(text), 'exists': False}
    return {
        'name': row.get('name', text),
        'id': row.get('id'),
        'exists': True,
        'updated_at': row.get('updated_at', ''),
        'has_list': bool(str(row.get('code_list') or '').strip()),
        'has_detail': bool(str(row.get('code_detail') or '').strip()),
    }


def _csv_cell(row: dict, column: str) -> str:
    """一份配置文档 → CSV 里的一格。

    对象 / 数组写成 JSON 文本（`tags` 空也写 `[]`，读回来类型稳定）；
    `format_version` 每行都写一遍，导入时靠它确认「这确实是我们导出的」。
    """
    if column == 'format_version':
        return FORMAT_VERSION
    value = row.get(column)
    if column == 'enabled':
        return 'true' if value else 'false'
    if column == 'tags':
        return json.dumps(value or [], ensure_ascii=False)
    if column in JSON_OBJECT_COLUMNS:
        return json.dumps(value, ensure_ascii=False) if value else ''
    if value is None:
        return ''
    return value if isinstance(value, str) else str(value)


def _decode_csv(raw: bytes) -> str:
    """CSV 文本的编码：优先 UTF-8（带不带 BOM 都行），退回 GBK。

    Excel 另存过的文件常是 GBK/ANSI；解不出来说明多半选成了 xlsx，
    直接说清楚比抛一屏 `UnicodeDecodeError` 有用。
    """
    for encoding in ('utf-8-sig', 'gbk'):
        try:
            return raw.decode(encoding)
        except UnicodeDecodeError:
            continue
    raise HTTPException(400, '文件不是 UTF-8 / GBK 文本，解析不了（是不是选成了 .xlsx？）')


def _import_row(record: dict[str, str]) -> dict:
    """一行 CSV → 能交给 `store.import_code()` 的 payload；不合格抛 `ValueError`。

    这里只做「这行本身对不对」，名称规则复用 `check_name()`，
    `CONFIG` 缺失时的补全复用 `_fill_config_from_code()` —— 和 `POST /api/codes`
    是同一条路，不另写一套校验。
    """
    if (record.get('format_version') or '').strip() not in (FORMAT_VERSION, LEGACY_FORMAT_VERSION):
        raise ValueError(f"format_version 不是 {FORMAT_VERSION}（或旧版 {LEGACY_FORMAT_VERSION}），"
                         '这不是本平台导出的文件')
    payload: dict = {
        'name': check_name(record.get('name') or ''),
        'code_list': record.get('code_list') or '',
        'code_detail': record.get('code_detail') or '',
        'note': record.get('note') or '',
    }
    if not payload['code_list'].strip() and not payload['code_detail'].strip():
        raise ValueError('code_list / code_detail 都是空的（一份配置至少要有一份代码）')

    if 'interval' in record:
        text = (record.get('interval') or '').strip()
        if text:
            payload['interval'] = check_interval(text)
    if 'next_run_at' in record:
        text = (record.get('next_run_at') or '').strip()
        if text:
            if not text.lstrip('-').isdigit() or int(text) < 0:
                raise ValueError(f'next_run_at 必须是 13 位毫秒时间戳（非负整数），收到 {text!r}')
            payload['next_run_at'] = int(text)

    for column in JSON_OBJECT_COLUMNS:
        text = (record.get(column) or '').strip()
        if not text:
            continue
        try:
            value = json.loads(text)
        except ValueError as exc:
            raise ValueError(f'{column} 不是合法 JSON：{exc}') from exc
        if not isinstance(value, dict):
            raise ValueError(f'{column} 应该是 JSON 对象，实际是 {type(value).__name__}')
        payload[column] = value

    tags_text = (record.get('tags') or '').strip()
    if tags_text:
        try:
            tags = json.loads(tags_text)
        except ValueError as exc:
            raise ValueError(f'tags 不是合法 JSON 数组：{exc}') from exc
        if not isinstance(tags, list):
            raise ValueError('tags 应该是 JSON 数组，例如 ["要闻","政策"]')
        payload['tags'] = [str(tag).strip() for tag in tags if str(tag).strip()]
    else:
        payload['tags'] = []

    enabled_text = (record.get('enabled') or '').strip().lower()
    if enabled_text not in ('', 'true', 'false', '1', '0', 'yes', 'no'):
        raise ValueError(f'enabled 只能是 true / false，实际是 {record.get("enabled")!r}')
    payload['enabled'] = enabled_text in ('true', '1', 'yes')

    for column in ('created_at', 'updated_at'):
        value = (record.get(column) or '').strip()
        if value:
            payload[column] = value
    return payload


@codes_router.get('/export', summary='导出配置（CSV，触发浏览器下载；ids 可选）')
async def export_codes(ids: str = '') -> Response:
    """导出为 CSV：一行一份配置，**含代码正文**（这是「清库后还能恢复」的关键）。

    `ids` 逗号分隔；不给就是**全部**（脚本用）。页面上是多选，只会传选中的那几份。
    上限 `EXPORT_MAX`：一次导一堆等于把"留底"和"搬库"混在一起，不如分批。

    编码是 **UTF-8 带 BOM**：不带 BOM 的话，Windows 上双击用 Excel 打开中文就是乱码。
    每个格子都 QUOTE_ALL —— 代码里有逗号、引号、换行，不引起来就会串列。
    """
    picked = [part.strip() for part in (ids or '').split(',') if part.strip()]
    # 去重但保持传入顺序（导出的行序最终按 seq，这里只做去重和上限判断）
    picked = list(dict.fromkeys(picked))
    if len(picked) > EXPORT_MAX:
        raise HTTPException(400, f'一次最多导出 {EXPORT_MAX} 份（这次选了 {len(picked)} 份）')
    rows = store.export_codes(picked or None)
    if picked and not rows:
        raise HTTPException(404, '选中的配置都不存在了，刷新页面再试')
    buf = io.StringIO()
    writer = csv.writer(buf, quoting=csv.QUOTE_ALL, lineterminator='\r\n')
    writer.writerow(EXPORT_COLUMNS)
    for row in rows:
        writer.writerow([_csv_cell(row, column) for column in EXPORT_COLUMNS])
    data = buf.getvalue().encode('utf-8-sig')
    stamp = datetime.now().strftime('%Y%m%d_%H%M')
    return Response(
        data,
        media_type='text/csv; charset=utf-8',
        headers={
            'Content-Disposition': f'attachment; filename="spiderforge_codes_{stamp}.csv"',
            'Cache-Control': 'no-store',
        })


@codes_router.post('/import', summary='导入配置（只接受导出格式的 CSV）')
async def import_codes(request: Request, dry_run: bool = False) -> dict:
    """把导出的 CSV 导回来：**按名称覆盖**，同名的那份以文件为准。

    `dry_run=true` 只解析不写库，返回「将新建 / 将覆盖 / 失败」三份清单，
    前端拿它弹确认框 —— 误传一个旧文件就把代码覆盖掉，代价太高。

    校验顺序（任何一步不过都拒，不给"半导入"）：空文件 → 体积 → 编码 →
    表头逐列相等 → 每行 `format_version` / 名称 / 代码非空 / JSON 字段类型。
    单行不合格只跳过那一行，并在 `failed` 里带**行号**（含表头，所以第一条数据是第 2 行）。
    """
    raw = await request.body()
    if not raw:
        raise HTTPException(400, '文件是空的')
    if len(raw) > MAX_IMPORT_BYTES:
        raise HTTPException(400, f'文件太大（{len(raw) // 1024} KB，'
                                 f'上限 {MAX_IMPORT_BYTES // 1024} KB）')
    text = _decode_csv(raw)
    try:
        table = [row for row in csv.reader(io.StringIO(text))
                 if any(cell.strip() for cell in row)]      # 跳过 Excel 尾巴上的空行
    except csv.Error as exc:
        raise HTTPException(400, f'CSV 解析失败：{exc}') from exc
    if not table:
        raise HTTPException(400, '文件里没有内容')

    header = [cell.strip().lstrip('\ufeff') for cell in table[0]]
    if tuple(header) == EXPORT_COLUMNS:
        columns = EXPORT_COLUMNS
    elif tuple(header) == LEGACY_V1_COLUMNS:
        columns = LEGACY_V1_COLUMNS
    else:
        raise HTTPException(
            400,
            '这不是本平台导出的配置文件：表头不匹配。'
            f'（新版应有 {len(EXPORT_COLUMNS)} 列，旧版 {len(LEGACY_V1_COLUMNS)} 列，实际 {len(header)} 列；'
            '请直接用「导出」得到的文件，别用 Excel 编辑后另存）')

    created: list[str] = []
    updated: list[str] = []
    failed: list[dict] = []
    for row_no, cells in enumerate(table[1:], start=2):
        if len(cells) != len(columns):
            failed.append({'row': row_no, 'name': '',
                           'why': f'列数不对（{len(cells)} 列，应为 {len(columns)} 列）'})
            continue
        record = dict(zip(columns, cells))
        try:
            payload = _import_row(record)
            # 文件里没带 config_*（老版本导出）时，从代码里的 CONFIG 反推一份
            _fill_config_from_code(payload, strict=False)
        except ValueError as exc:
            failed.append({'row': row_no,
                           'name': (record.get('name') or '').strip(),
                           'why': str(exc)})
            continue
        if dry_run:
            target = updated if store.code_exists(payload['name']) else created
            target.append(payload['name'])
        else:
            _id, is_new = store.import_code(payload)
            (created if is_new else updated).append(payload['name'])

    return {'ok': True, 'dry_run': bool(dry_run), 'total': len(table) - 1,
            'created': created, 'updated': updated, 'failed': failed}


@codes_router.get('/{code_id}', summary='取一份（含 config_list / config_detail + 代码）')
async def get_code(code_id: str) -> dict:
    row = store.get_code(code_id)
    if not row:
        raise HTTPException(404, '配置不存在')
    return row


@codes_router.put('/{code_id}', summary='更新代码 / 配置（名称是主键，不在这里改）')
async def update_code(code_id: str, payload: CodeIn, request: Request) -> dict:
    row = store.get_code(code_id)
    if not row:
        raise HTTPException(404, '配置不存在')
    data = _payload(payload)
    if payload.config_json is not None:
        raise HTTPException(400, 'config_json 已改名为 config_list / config_detail，旧字段不再支持')
    name = (data.pop('name', None) or '').strip()
    if name:
        try:
            name = check_name(name)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        if name != row.get('name'):
            raise HTTPException(400, '名称是唯一标识，不能直接改；要改名请用新名称新建一份')
    # 宽松模式：老配置里的代码可能没有 CONFIG，不能因此让「保存」直接失败。
    # 传 existing：库里已经有 config_* 的，不重新推断（保护「来路」）。
    _fill_config_from_code(data, strict=False, existing=row)
    store.update_code(code_id, data, _base_url(request))
    return store.get_code(code_id)


@codes_router.get('/{code_id}/doc', summary='ES 里的原始文档（排查用，不用开 kibana）')
async def get_code_doc(code_id: str) -> dict:
    """返回 `{found, index, id, version, source}` —— source 就是 ES 里那份 `_source`。

    首页「查看配置」用它：想确认某个字段到底存没存、存成什么类型，一眼能看见。
    和 `GET /api/codes/{id}` 的区别是那个返回的是「接口结构」，这个是「库里原样」。
    """
    doc = store.get_doc(code_id)
    if not doc.get('found'):
        raise HTTPException(404, '配置不存在')
    return doc


@codes_router.delete('/{code_id}', summary='删除（连带它采到的数据）')
async def delete_code(code_id: str) -> dict:
    store.delete_code(code_id)
    return {'ok': True}


@codes_router.delete('/{code_id}/data', summary='只删采到的数据，配置保留')
async def delete_code_data(code_id: str) -> dict:
    if not store.get_code(code_id):
        raise HTTPException(404, '配置不存在')
    counts = store.delete_code_data(code_id)
    return {'ok': True, **counts}
