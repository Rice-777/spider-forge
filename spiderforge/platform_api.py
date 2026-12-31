# -*- coding: utf-8 -*-
# -------------------------------------------------
# File:          platform_api.py
# IDE:           PyCharm
# Description:   平台注入到临时代码里的写库能力（子进程内直连 ES）
# Author:        Rice
# date:          2026/11/13
# -------------------------------------------------
"""平台注入到「临时代码」里的写库能力（纯 ES 版）。

临时代码由 POST /api/codes/{id}/compose 生成，里面会出现：

    from platform_api import save_rows, save_detail, paging_stop

详情脚本一次处理**一个** url（`CONFIG['url']`），批量是外部程序挑 url、逐个跑：
没处理过的行用 `GET /api/data?handled=0` 取。
抓失败/要跳过就自己写一个结果码（不写正文）：

    mark_detail_status('404')        # or mark_detail_status('skip:domain')

父进程通过环境变量告诉本模块往哪写、属于哪份代码：

    PLATFORM_ES_URL      Elasticsearch 地址（https://127.0.0.1:9200）
    PLATFORM_ES_KEY      ApiKey
    PLATFORM_CODE_ID     当前配置 id（sha256(名称)，字符串）—— 列表入库 / last_run_at 用；
                         详情入库只需要 `PLATFORM_DATA_ID`
    PLATFORM_DATA_ID     这一行在 sf_data_raw 的 _id —— 详情所有写库（save_detail /
                         mark_detail_status / detail_list_domain）都用它定位文档
                         （从数据行运行、批量传 data_id 时由父进程带上）

之所以放在子进程里直写，是为了让「逐页入库」真正逐页发生：
每采完一页就落库，中断时前面的页已经保存。

去重规则：采集数据的 _id = sha256(https 化的 url)，**一条 url 一条文档**。
写库全用 `create`，重复交给 ES 挡 —— 撞 _id 返回 409，就算「已存在，跳过」（不查库、不覆盖）：

    本页重复的 url   → 只留第一条
    库里已有         → 跳过（不管属于哪个配置）
    库里没有         → 新建

确实要刷新已有记录时显式传 overwrite=True：走 update + script 只替换 `payload_list`
（文档不存在才 upsert），所以 created_at / meta / 详情状态字段都不会被动：

    save_rows(rows, overwrite=True)
    save_detail(row, overwrite=True)      # 按 PLATFORM_DATA_ID 定位

列表翻页的「连续几页没新增就停」也在这里：save_rows(..., repeat=1) 把结果记进 _PAGING，
生成的脚本用 paging_stop() 取（-1 = 不限）。

每条记录统一存成 `payload_list` / `payload_detail`：`{fields, config}`。

注意：本模块运行在子进程里，**不要改 print → logging**。
子进程的 stdout 就是 SSE 的日志通道，print 是协议的一部分。
"""
import json
import os
import sys
import time
from datetime import datetime
from urllib.parse import urlsplit

from store.store_utils import (COLLECT_INTERVAL_DEFAULT, COLLECT_INTERVAL_MAX,
                               COLLECT_INTERVAL_MIN, INDEX_CODES, INDEX_DATA,
                               doc_id, ensure_indices, get_client, now_ms)
from validators import brief, extract_detail_from_list, prepare

CODE_ID = os.environ.get('PLATFORM_CODE_ID') or ''
# 这一行数据在 sf_data_raw 里的 _id（详情脚本从某一行点「运行」时由平台带上）
DATA_ID = os.environ.get('PLATFORM_DATA_ID') or ''

EVENT_PREFIX = '@@EVENT@@'

_CLIENT = None
# 当前配置的信息缓存：每个子进程查一次（列表每页入库都要用 name；next_run_at 计算要 interval）
_CODE_INFO = {'fetched': False, 'name': '', 'interval': COLLECT_INTERVAL_DEFAULT}


def _code_info() -> dict:
    """列表入库时读当前配置（CODE_ID）的 name / interval，每个子进程只查一次。

    没有 CODE_ID / 配置缺失 / ES 异常返回默认值（不挡入库，只是数据文档里没有名字快照）。
    """
    if _CODE_INFO['fetched']:
        return _CODE_INFO
    _CODE_INFO['fetched'] = True
    if not CODE_ID:
        return _CODE_INFO
    try:
        found = _es().get(index=INDEX_CODES, id=CODE_ID,
                          _source=['name', 'interval'], ignore=[404])
    except Exception:  # noqa: BLE001  ES 抖动不该打断采集
        return _CODE_INFO
    if found.get('found'):
        src = found.get('_source') or {}
        _CODE_INFO['name'] = str(src.get('name') or '')
        try:
            interval = int(src.get('interval') or COLLECT_INTERVAL_DEFAULT)
        except (TypeError, ValueError):
            interval = COLLECT_INTERVAL_DEFAULT
        _CODE_INFO['interval'] = max(COLLECT_INTERVAL_MIN,
                                     min(COLLECT_INTERVAL_MAX, interval))
    return _CODE_INFO


def _code_name() -> str:
    """列表入库时写进数据文档的 `code_name`：当前配置（CODE_ID）在 sf_codes 里的 name。"""
    return _code_info()['name']


def detail_list_domain() -> str:
    """当前详情行对应的列表页 host（`payload_list.config.url` 的 hostname）；取不到返回 ''。

    详情模板在 `build_fetcher(CONFIG)` 前调它写进 `CONFIG['_list_domain']`，
    fetcher 据此做跨主域拦截（`DomainError`）。没有 `PLATFORM_DATA_ID` / 查不到文档 → ''
    （不拦，裸测或没带 data_id 的批量自己负责）。ES 查询异常也吞掉返回 ''，别让守卫挡住采集。
    """
    if not DATA_ID:
        return ''
    try:
        found = _es().get(index=INDEX_DATA, id=DATA_ID, _source=['payload_list'], ignore=[404])
    except Exception:  # noqa: BLE001
        return ''
    if not found.get('found'):
        return ''
    payload = (found.get('_source') or {}).get('payload_list') or {}
    cfg = payload.get('config') if isinstance(payload, dict) else None
    url = str((cfg or {}).get('url') or '') if isinstance(cfg, dict) else ''
    if not url:
        return ''
    try:
        return urlsplit(url).hostname or ''
    except Exception:  # noqa: BLE001
        return ''


def _es():
    """懒加载 ES 客户端（缓存变量名不能叫 _es，否则被同名函数覆盖）。"""
    global _CLIENT
    if _CLIENT is None:
        _CLIENT = get_client()
        ensure_indices()
    return _CLIENT


def _now():
    return datetime.now().strftime('%Y-%m-%d %H:%M:%S')


# 连续「整页没有新增」的页数：给 paging_stop() 用（每个子进程一份）
_PAGING = {'empty_pages': 0, 'stop': False}


def paging_stop():
    """上一次 `save_rows()` 之后，是不是该停止翻页了。

    连续 `repeat` 页都没有新增就返回 True（`repeat=-1` 永远 False）。
    生成的脚本在入库后加一句 `if paging_stop(): break`。
    """
    return _PAGING['stop']


def _count_empty_page(written, repeat):
    """记一页的结果：有新增就清零，没新增就累加，够数了置 stop。"""
    if repeat < 0:                       # -1：不管重复，一直翻到底
        _PAGING['empty_pages'] = 0
        _PAGING['stop'] = False
        return
    if written:
        _PAGING['empty_pages'] = 0
        _PAGING['stop'] = False
        return
    _PAGING['empty_pages'] += 1
    if _PAGING['empty_pages'] >= max(1, repeat):
        _PAGING['stop'] = True
        print(f'repeat(empty_pages): {_PAGING["empty_pages"]} ✔')


def _refresh_now():
    """把已写入的数据刷成可搜索状态（一次，不是每页一次）。

    入库本身是 `refresh=False`（每页强制刷新是整轮采集最贵的一下），
    读侧靠 ES 默认 1s 自动 refresh；但"采集刚跑完就点刷新"的人会以为数据丢了，
    所以在进程退出前补这一次，代价几十毫秒。
    """
    try:
        _es().indices.refresh(index=INDEX_DATA)
    except Exception as exc:  # noqa: BLE001  刷不动不影响已写入的数据
        print(f'refresh 失败（数据已写入，等 ES 自动刷新即可）：{exc}')


# 这一轮到底写过东西没有：写过才刷，没写就别多打一次 ES
_WROTE = {'on': False}


def _mark_wrote() -> None:
    _WROTE['on'] = True


# 「上一次成功运行」每个子进程只写一次：save_rows 每页都会调，逐页写 sf_codes 太浪费
_RUN_MARKED = {'on': False}


def _mark_last_run() -> None:
    """第一页列表保存时写回配置：`last_run_at` + 按 `interval` 算 `next_run_at`（13 位 ms）。

    只在**列表入库**时触发（详情运行不算"跑过这个配置"的列表采集）；
    每个子进程只写一次（`save_rows` 每页都会调，逐页写 sf_codes 太浪费）。
    写失败不影响入库，打一行就够了。
    """
    if _RUN_MARKED['on'] or not CODE_ID:
        return
    _RUN_MARKED['on'] = True
    interval = _code_info()['interval']
    next_run_at = now_ms() + int(interval) * 1000
    try:
        _es().update(index=INDEX_CODES, id=CODE_ID,
                     doc={'last_run_at': _now(), 'next_run_at': next_run_at}, refresh=False)
    except Exception as exc:  # noqa: BLE001  ES 抖动不该打断采集
        print(f'last_run_at / next_run_at 写入失败（不影响入库）：{exc}')


def flush_index() -> None:
    """结束前把已写入的数据刷成可搜索状态（`runner_child` 在脚本跑完后调用）。

    **不能放 atexit**：解释器退出阶段再发 ES 请求，urllib3 的连接池 `queue.get`
    会永远阻塞（实测卡死，子进程下不来、SSE 也就永远不结束）。
    放在正常流程里、`done` 事件之前调用，既安全又能保证"看到 done 时数据已经可查"。
    """
    if _WROTE['on']:
        _refresh_now()


def _bulk_count(result, kinds):
    """拆 bulk 结果：(新增成功, 更新成功, 撞 _id 的重复, 错误列表)。

    `kinds` 与 `result["items"]` 一一对应（`create` / `update`）。
    409 = `create` 撞了已存在的 `_id`，正是 ES 替我们挡掉的重复。
    """
    created = updated = conflict = 0
    errors = []
    ok_ids = set()
    for kind, item in zip(kinds, result.get('items', [])):
        info = item.get(kind) or {}
        status = info.get('status')
        if info.get('error'):
            if status == 409:
                conflict += 1
            else:
                errors.append(info['error'])
            continue
        if kind == 'create' or status == 201:
            created += 1            # 201 = create 成功，或 update 走了 upsert 新建
        else:
            updated += 1
        if info.get('_id'):
            ok_ids.add(info['_id'])
    return created, updated, conflict, errors, ok_ids


def _emit_item(title, url):
    sys.stdout.write(EVENT_PREFIX + json.dumps(
        {'_type': 'item', 'title': str(title or ''), 'url': str(url or '')},
        ensure_ascii=False) + '\n')
    sys.stdout.flush()


def save_rows(items, strict=False, overwrite=False, repeat=1, before_save=None):
    """逐页入库列表：**去重交给 Elasticsearch**，返回本页新增条数。

    一条 url 一条文档（`_id` = sha256(https 化的 url)），列表这一次只写 `payload_list`，
    新建时带上 `code_id` / `code_name`（当前配置名称快照，见 `_code_name()`）、
    `is_detail_handled: False`、`meta: {}`（`meta` 是留给外部程序的字段，平台只在这里
    初始化，不读不改；普通列表行不写 `detail_status` / `detail_at`，带 `content_from_list` 的除外，见下）；之后详情入库只改 `payload_detail` 和
    详情状态字段，列表 `overwrite=True` 也只替换 `payload_list`，不动 `meta`。

    **列表里直接带了详情**（`fields['content_from_list'] = {'content': ..., '其它详情字段': ...}`）：
    入库前会自动按详情规则归一（见 `validators.extract_detail_from_list()`），同一份文档写入时
    一并带上 `payload_detail = {'fields': <归一后的详情>, 'config': {}}`、`is_detail_handled=True`、
    `detail_status`（content 有效 `ok.`，否则 `ContentError: no valid data`）、`detail_at`、
    `updated_at`；`content_from_list` 本身不留在 `payload_list.fields` 里。`overwrite=True`
    且这条带详情时也会替换 `payload_detail` 并刷新详情状态（`meta` 仍不动）。

    `_id` 已经存在（`create` 撞 409）→ **一律跳过、不覆盖**，只计入日志里的 `conflict`：
    一条数据只归第一个采到它的配置，重复采集不改写已有内容。

    确实要刷新已有列表数据时显式传 `overwrite=True`：走 script 整体替换 `payload_list`
    （不用 `doc` —— 对 object 是递归合并，删掉的键会复活）。返回**本页真正写进去的条数**
    （`created + updated`），没有配置身份时返回 `None`（"运行测试"不带入库）。

    每条先过 `validators.prepare()`：能修的修，修不了的跳过并打印原因。
    约定字段（列表 `title` / `url` / `date`；`content` 只属详情）取不到会被填默认值，
    `prepare()` 的 `filled` 会记下填了哪几个，这里汇总打印「字段不合格已填默认值：…」。

    `strict=True`：**整页先校验完，把所有问题（不合格行 + 将被填默认值的行）一次抛出来**
    （此时 `bulk` 还没发生，所以这一页一条都没写）。语义变了之后不要再用它做"跳过坏数据"用。

    `before_save`：生成脚本里那个同名的 hook，在 `prepare()` **之前**逐条调用。
    默认实现是 `validators.normalize_row()`（和 `prepare()` 共用一套归一/默认规则），
    所以正常情况走完 hook 后 `filled` 为空。hook 返回新对象时写回 `items[idx]`：
    打印循环在 `save_rows` 之后读 `items`，原地改 `fields` 本来就同步，返回新对象也保持一致。
    hook 里 `normalize_row` 填的默认值记在 row 顶层 `_filled`（内部键，不进 payload），
    这里并入 `filled_counts` 汇总与 `strict` 判定，旧脚本/自定义 hook 不调 `normalize_row` 时行为不变。
    """
    if not items:
        return 0
    if not CODE_ID:
        print('这条配置还没有 id（多半是在「运行测试」里跑的），跳过入库')
        return None
    _mark_last_run()          # 记「上一次成功运行」：每个子进程只写一次
    code_name = _code_name()  # 配置名称快照（sf_codes.name，查一次缓存）
    ts = _now()
    docs = []
    seen = set()
    skipped = []
    dropped = []
    problems = []             # (谁, 原因)：strict 时一次性抛出来
    filled_counts: dict[str, int] = {}
    repeated = 0
    for idx, it in enumerate(items):
        # 用户 hook：入库前处理（清洗 / 过滤 / 拼地址）。在 prepare 之前，
        # 所以它能救回一条 prepare 本来会丢掉的记录。
        if before_save is not None:
            who = brief(it)              # 先记下是谁，hook 可能把它改成 None
            try:
                it = before_save(it)
            except Exception as exc:  # noqa: BLE001  用户代码什么都能抛
                msg = f'before_save 处理失败：{type(exc).__name__}: {exc}'
                problems.append((who, msg))
                dropped.append((who, 'before_save 抛异常'))
                continue
            if not it:
                dropped.append((who, 'before_save 返回空'))
                continue
            # hook 返回新对象时写回 page_rows：默认打印循环在 save_rows 之后读 items，
            # 不写回它看到的就是 hook 前（原地改 fields 的情况本来就同步，不受影响）
            if isinstance(items, list) and it is not items[idx]:
                items[idx] = it
        # 列表里内嵌的详情（content_from_list）：默认 normalize_row 已处理；自定义 hook 没调
        # normalize_row 时这里再兜底摘一次，保证它不会留在 payload_list 也不会丢详情。
        detail_meta = extract_detail_from_list(it) if isinstance(it, dict) else None
        ok, rec, why = prepare(it, 'list')
        if not ok:
            problems.append((brief(it), why))
            skipped.append((brief(it), why))
            continue
        # 字段靠默认值的行：prepare 兜底的（hook 没补）与 normalize_row 在 hook 里补的
        # （`_filled` 标记）合并统计；strict 对两种一视同仁，仍算「将填默认值」问题。
        filled_names = list(rec['filled'])
        if isinstance(it, dict):
            for _name in it.get('_filled') or []:
                if _name not in filled_names:
                    filled_names.append(_name)
        if filled_names:
            for _name in filled_names:
                filled_counts[_name] = filled_counts.get(_name, 0) + 1
            if strict:
                problems.append((brief(it), '字段不合格（将填默认值）：'
                                          + '、'.join(filled_names)))
                continue           # 反正整页要抛，不用攒进 docs
        _id = doc_id(rec['url'])
        if _id in seen:                 # 同一页里重复出现的链接，只留第一条
            repeated += 1
            continue
        seen.add(_id)
        detail = None
        if detail_meta:
            detail = {
                'payload': {'fields': detail_meta.get('fields') or {},
                            'config': detail_meta.get('config') or {}},
                'status': str(detail_meta.get('status') or 'ok.'),
            }
        docs.append((_id, rec['title'], rec['url'], rec['payload'], detail))
    if dropped:
        print(f'before_save 丢弃 {len(dropped)} 条（本页 {len(items)} 条）：')
        for who, why in dropped[:5]:
            print(f'  · {who} → {why}')
        if len(dropped) > 5:
            print(f'  · …还有 {len(dropped) - 5} 条')
    if skipped:
        print(f'跳过 {len(skipped)} 条不合格数据（本页 {len(items)} 条）：')
        for who, why in skipped[:8]:
            print(f'  · {who} → {why}')
        if len(skipped) > 8:
            print(f'  · …还有 {len(skipped) - 8} 条')
    if filled_counts and not strict:
        summary = '、'.join(f'{name} {count} 条' for name, count in filled_counts.items())
        print(f'字段不合格已填默认值（本页）：{summary}')
    if strict and problems:
        head = f'列表数据不合格 {len(problems)} 条（strict=True，本页未入库）：'
        lines = [f'  · {who} → {why}' for who, why in problems[:20]]
        if len(problems) > 20:
            lines.append(f'  · …还有 {len(problems) - 20} 条')
        raise ValueError(head + '\n' + '\n'.join(lines))
    if not docs:
        print('本页没有可入库的记录')
        return 0

    es = _es()
    actions = []
    kinds = []
    for _id, _title, _url, payload, detail in docs:   # title/url 只在下面的 _emit_item 用
        base_doc = {'code_id': CODE_ID, 'code_name': code_name,
                    'payload_list': payload, 'created_at': ts,
                    'is_detail_handled': False, 'meta': {}}
        if detail:
            # 列表里带回了详情：同一份文档直接落 payload_detail + 详情状态（不再等详情任务）
            base_doc.update({
                'payload_detail': detail['payload'],
                'is_detail_handled': True,
                'detail_status': detail['status'],
                'detail_at': ts,
                'updated_at': ts,
            })
        if overwrite:
            # 已经是同一份文档了，覆盖就是整体替换 payload_list（script，不是 doc 合并）；
            # 文档不存在（只有详情的、或全新）就用 upsert 建。
            actions.append({'update': {'_index': INDEX_DATA, '_id': _id}})
            if detail:
                script = ('ctx._source.payload_list = params.p;'
                          'ctx._source.payload_detail = params.d;'
                          'ctx._source.is_detail_handled = true;'
                          'ctx._source.detail_status = params.s;'
                          'ctx._source.detail_at = params.ts;'
                          'ctx._source.updated_at = params.ts;')
                params = {'p': payload, 'd': detail['payload'],
                          's': detail['status'], 'ts': ts}
            else:
                script = 'ctx._source.payload_list = params.p;'
                params = {'p': payload}
            actions.append({'script': {'source': script, 'params': params},
                            'upsert': base_doc})
            kinds.append('update')
        else:
            actions.append({'create': {'_index': INDEX_DATA, '_id': _id}})
            actions.append(base_doc)
            kinds.append('create')

    if repeated:
        print(f'本页有 {repeated} 条重复链接，按 _id 去重')

    started = time.perf_counter()
    # refresh=False：每页强制 refresh 是整轮采集里最贵的一下（实测 63.9ms → 13.8ms）。
    # 去重不受影响 —— `op_type=create` 撞 _id 走的是实时 GET（translog），不看 refresh。
    # 读侧靠 ES 默认的 1s 自动 refresh；这一轮判定停止时再补一次，保证数据立刻可见。
    result = es.bulk(operations=actions, refresh=False)
    _mark_wrote()        # 写过数据 → 进程退出前补一次 refresh（见 flush_index）
    cost = time.perf_counter() - started      # 只算写 ES 这一下
    created, updated, conflict, errors, ok_ids = _bulk_count(result, kinds)
    if errors:
        print(f'入库有 {len(errors)} 条失败（例：{str(errors[0].get("reason", ""))[:120]}）')

    written = created + updated
    print(f'saved {written} (created {created} updated {updated} '
          f'conflict {conflict})   cost: {cost:.2f}s')
    for _id, title, url, _p, _d in docs:
        if _id in ok_ids:
            _emit_item(title, url)
    # 翻页停止只看「真正新增」：撞 _id 跳过的、overwrite 覆盖的都不算，否则永远停不下来
    _count_empty_page(created, repeat)
    return written


def mark_detail_status(status='ok.'):
    """只更新当前数据行的处理状态（不写 `payload_detail`）：抓失败/要跳过时在脚本里调。

        mark_detail_status('404')
        mark_detail_status('skip:domain')

    写 `is_detail_handled=True`、`detail_status=status`、`detail_at=now`；
    只按 `PLATFORM_DATA_ID` 定位（不需要 `PLATFORM_CODE_ID`）。缺 data_id 或文档不存在直接抛 `ValueError`。
    """
    _id = str(DATA_ID or '').strip()
    if not _id:
        raise ValueError('缺少 PLATFORM_DATA_ID：请从数据行「运行」详情，或批量运行时传入 data_id')
    ts = _now()
    try:
        _es().update(index=INDEX_DATA, id=_id, refresh=False, script={
            'source': ('ctx._source.is_detail_handled = true;'
                       'ctx._source.detail_status = params.s;'
                       'ctx._source.detail_at = params.ts;'
                       "if (ctx._source.containsKey('detail_error')) "
                       "{ ctx._source.remove('detail_error'); }"),
            'params': {'s': str(status), 'ts': ts},
        })
    except Exception as exc:  # noqa: BLE001
        raise ValueError(f'更新详情状态失败（data_id={_id}）：{exc}') from exc
    return True


def save_detail(item, detail_url='', overwrite=False, before_save=None, strict=False,
                detail_status='ok.'):
    """详情入库：写当前数据行的 `payload_detail` 并更新处理状态（单一文档）。

    身份只用环境变量 `PLATFORM_DATA_ID`（`sf_data_raw._id`），**不需要 `PLATFORM_CODE_ID`**：
    不用 `detail_url` 算 `_id`。`detail_url` 只作日志展示/旧脚本调用兼容；
    content 清洗的链接补全基准取它或 `row['config']['url']`。

    写入的状态位（同一条文档）：

        is_detail_handled = True                    # 列表入库时是 False
        detail_status     = 参数传入（默认 'ok.'）  # 请求+解析都正常的默认流程
        detail_at         = 当前时间
        payload_detail    = {'fields': {...}, 'config': {...}}

    `is_detail_handled=True` 且 `overwrite=False` → 跳过（不改任何字段）；`overwrite=True`
    才整段替换重写。`payload_list` / `created_at` 一律不碰。

    **任何非正常情况都 `raise ValueError`**：缺 `PLATFORM_DATA_ID`、
    before_save 抛异常或返回空、数据行不存在、content 过不了校验等
    （唯一算正常的是「已处理且未 overwrite」：打印跳过并返回 False）。
    **不再校验 `code_id` 归属**：文档由 `PLATFORM_DATA_ID` 唯一确定，只要求该行存在。

    **约定字段**（2026-12-15）：详情只管 `content`——取不到就填 `config.DEFAULT_CONTENT`；
    默认走完保存就是 `handled=True, status='ok.', content=占位`，要表达跳过/失败请传
    `detail_status='skip:domain'` 或在真正跑之前调 `save_detail(..., detail_status=…)` /
    `mark_detail_status(...)`。

    `strict=True`：content 靠默认值 fill 时抛 ValueError。
    """
    if not isinstance(item, dict):
        raise ValueError(f'详情记录不是字典（{type(item).__name__}）')
    _id = str(DATA_ID or '').strip()
    if not _id:
        raise ValueError('缺少 PLATFORM_DATA_ID：请从数据行「运行」详情，或批量运行时传入 data_id')
    merged = dict(item)
    # fields 不复制：before_save 约定原地改 row['fields']，详情模板的 pprint 在
    # save_detail 之后读的是同一个 row —— 复制一层会让打印停在 hook 前。
    if not isinstance(merged.get('fields'), dict):
        merged['fields'] = {}
    if before_save is not None:
        try:
            merged = before_save(merged)
        except Exception as exc:  # noqa: BLE001  用户代码什么都能抛
            raise ValueError(f'before_save 处理失败：{type(exc).__name__}: {exc}') from exc
        if not merged or not isinstance(merged, dict):
            raise ValueError('before_save 返回空（详情必须有记录才能入库）')
        # hook 返回新 row 时把 fields 和填充标记写回调用方手里的 row，打印才和入库一致
        if isinstance(merged.get('fields'), dict):
            item['fields'] = merged['fields']
        if merged.get('_filled'):
            item['_filled'] = merged['_filled']

    cfg = merged.get('config')
    base_url = str(detail_url or (cfg.get('url') if isinstance(cfg, dict) else '') or '').strip()
    ok, rec, why = prepare(merged, 'detail', url_hint=base_url)
    if not ok:
        raise ValueError(f'详情数据不合格：{why}')
    payload = rec['payload']
    filled_names = list(rec['filled'])
    for _name in (merged.get('_filled') or []):
        if _name not in filled_names:
            filled_names.append(_name)
    if filled_names:
        names = '、'.join(filled_names)
        if strict:
            raise ValueError(f'详情数据不合格（strict=True，未入库）：{base_url or _id} → '
                             f'字段将填默认值：{names}')
        print(f'详情字段已填默认值：{names}（{base_url or _id}）')

    es = _es()
    found = es.get(index=INDEX_DATA, id=_id, ignore=[404],
                   _source=['is_detail_handled', 'payload_list'])
    if not found.get('found'):
        raise ValueError(f'数据行不存在（data_id={_id}）：请先跑列表入库')
    src = found.get('_source') or {}
    if src.get('is_detail_handled') and not overwrite:
        print(f'详情已处理，跳过（overwrite=True 才覆盖）：{base_url or _id}')
        return False

    display_url = base_url
    if not display_url:
        list_fields = ((src.get('payload_list') or {}).get('fields') or {})
        display_url = str(list_fields.get('url') or _id)
    ts = _now()
    started = time.perf_counter()
    _write_detail(es, _id, payload, ts, detail_status)
    cost = time.perf_counter() - started
    print(f'详情已入库: {display_url}   cost: {cost:.2f}s   detail_status={detail_status}')
    _emit_item(rec['title'], display_url)
    return True


def _write_detail(es, _id, payload, ts, detail_status='ok.'):
    """把详情写进已有文档：替换 payload_detail + 更新 is_detail_handled / detail_status / detail_at。"""
    es.update(index=INDEX_DATA, id=_id, refresh=True, script={
        'source': ('ctx._source.payload_detail = params.p;'
                   'ctx._source.is_detail_handled = true;'
                   'ctx._source.detail_status = params.s;'
                   'ctx._source.detail_at = params.ts;'
                   'ctx._source.updated_at = params.ts;'
                   "if (ctx._source.containsKey('detail_error')) "
                   "{ ctx._source.remove('detail_error'); }"),
        'params': {'p': payload, 'ts': ts, 's': str(detail_status)},
    })


