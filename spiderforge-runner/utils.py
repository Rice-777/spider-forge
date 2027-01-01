# -*- coding: utf-8 -*-
"""
-------------------------------------------------
File:          utils
IDE:           PyCharm
Description:
Author:        Rice
date:          2026/12/20 00:13
-------------------------------------------------
"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent / 'spiderforge'
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import json
import random
import subprocess
import threading
import time

from elasticsearch import helpers

from config import BASE_DIR, DEFAULT_TIMEOUT, RUNNER, worker_python
from exec.exec_compose_cst import compose
from proc import EVENT_PREFIX, job_env
from store import store
from store.store_utils import (COLLECT_INTERVAL_DEFAULT, COLLECT_INTERVAL_MAX,
                               COLLECT_INTERVAL_MIN, INDEX_CODES, INDEX_DATA,
                               get_client, now_ms)


enabled = True
time_out = 7777


def execute(code: str, *, code_id: str = '', data_id: str = '', timeout: float = DEFAULT_TIMEOUT) -> int:
    spec = json.dumps({'code': code, 'work_file': 'forge_runner.py'}, ensure_ascii=False).encode('utf-8')
    proc = subprocess.Popen(
        [worker_python(), '-u', str(RUNNER)],
        cwd=str(BASE_DIR), env=job_env(code_id, data_id), bufsize=0,
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)

    killer = threading.Timer(timeout, proc.kill)
    killer.start()
    try:
        proc.stdin.write(spec)
        proc.stdin.close()
        for line in iter(proc.stdout.readline, b''):
            text = line.decode('utf-8', 'replace')
            if text.startswith(EVENT_PREFIX):
                continue
            sys.stdout.write(text)
            sys.stdout.flush()
        return proc.wait()
    finally:
        killer.cancel()


def util_compose(_code: str, _hook_config: dict | None = None, _params: dict | None = None) -> str:
    result = compose(_code, _hook_config, _params)
    for warning in result.get('warnings') or []:
        print(f'[compose] {warning}', file=sys.stderr)
    return result['code']


def mark_next_run(_code_id: str, interval) -> None:
    """列表任务跑完后（无论是否有数据/是否失败）推进 `next_run_at`，保证间隔生效。

    成功有数据时 platform_api._mark_last_run 已在第一页保存时写过一次；
    这里兜底「空页 / 请求失败 / 脚本异常」这些不走 save_rows 的情况，并让间隔从本轮结束算起。
    """
    try:
        seconds = int(interval or COLLECT_INTERVAL_DEFAULT)
    except (TypeError, ValueError):
        seconds = COLLECT_INTERVAL_DEFAULT
    seconds = max(COLLECT_INTERVAL_MIN, min(COLLECT_INTERVAL_MAX, seconds))
    try:
        get_client().update(index=INDEX_CODES, id=str(_code_id),
                            doc={'next_run_at': now_ms() + seconds * 1000}, refresh=False)
    except Exception as exc:  # noqa: BLE001
        print(f'[runner] next_run_at 更新失败（code_id={_code_id}）：{exc}')


def get_task_by_id(_id: str, _kind: str = 'list'):
    row = store.get_code(_id)
    if not row:
        raise SystemExit(f'这条数据归属的配置不存在: {_id}')
    if not (row.get(f'code_{_kind}') or '').strip():
        raise SystemExit(f'配置「{row.get("name")}」没有找到对应的代码')
    return row


def auto_scroll_search(_index, _query, _scroll_time='5m'):
    assert _query, 'None valid query'
    return helpers.scan(client=get_client(), query=_query, index=_index, scroll=_scroll_time)


def get_task_by_slice(_slice_id, _max_slice, _type):
    query_base = {
        'query': {'bool': {'must': [{'term': {'enabled': enabled}}]}},
        'slice': {'id': _slice_id, 'max': _max_slice},
    }

    if _type == 'list':
        # 只挑到期的：next_run_at <= 现在（新建/刚启用时是 0，立即可跑）。
        # detail 切片不受 next_run_at 限制：有未处理数据就继续采详情。
        query = {
            'query': {'bool': {'must': [
                {'term': {'enabled': enabled}},
                {'range': {'next_run_at': {'lte': now_ms()}}},
            ]}},
            '_source': ['name'],
            'slice': {'id': _slice_id, 'max': _max_slice},
        }
        tasks = {hit['_id']: hit['_source']['name']
                 for hit in auto_scroll_search(INDEX_CODES, query)}
        result = list(tasks.items())
        random.shuffle(result)
        return result

    if _type == 'detail':
        query = {**query_base, '_source': False}
        code_ids = [hit['_id'] for hit in auto_scroll_search(INDEX_CODES, query)]
        random.shuffle(code_ids)
        return [code_ids[i:i + 50] for i in range(0, len(code_ids), 50)]

    return []


def get_task_by_code_ids(_code_ids: list):
    query = {
        'size': 0,
        'query': {
            'bool': {
                'filter': [
                    {'terms': {'code_id': _code_ids}},
                    {'bool': {'must': [{'term': {'is_detail_handled': False}}]}},
                ],
            }
        },
        'aggs': {
            'by_code_id': {
                'terms': {'field': 'code_id', 'size': len(_code_ids)},
                'aggs': {
                    'pending_docs': {
                        'top_hits': {
                            'size': 10,
                            'sort': [{'payload_list.date_ts': {'order': 'desc'}}],
                            '_source': ['payload_list.fields', 'code_id', 'code_name'],
                        }
                    }
                },
            }
        },
    }

    res = get_client().search(index=INDEX_DATA, body=query)
    buckets = res['aggregations']['by_code_id']['buckets']
    for bucket in buckets:
        print(bucket['key'], bucket['doc_count'])
    merged = [
        {'_id': hit['_id'], **hit['_source']}
        for bucket in buckets
        for hit in bucket['pending_docs']['hits']['hits']
    ]
    random.shuffle(merged)
    return merged


def get_list_run_time_hook(_save_hook_enabled=False):
    save_hook = {
        'type': 'line',
        'contains': ['save_rows(', 'before_save=', "get('before_save')"],
        'where': 'replace',
        'code': "save_rows(page_rows, strict=True, overwrite=False, repeat=1, before_save=globals().get('before_save'))",
    }

    runtime_hook = {
        'hooks': [
            {
                'type': 'stmt',
                'var': 'CONFIG',
                'where': 'after',
                'code': 'CONFIG["delay"]=1.7',
            },
            {
                'type': 'stmt',
                'var': 'CONFIG',
                'where': 'after',
                'code': 'CONFIG["page"]["end"]=777',
            },
        ]
    }
    if _save_hook_enabled:
        runtime_hook['hooks'].append(save_hook)

    return runtime_hook


def get_detail_run_time_hook(_save_hook_enabled=False):
    save_hook = {
        'type': 'line',
        'contains': ['save_detail(', 'before_save=', "get('before_save')"],
        'where': 'replace',
        'code': "save_detail(row, overwrite=False, before_save=globals().get('before_save'), detail_status=locals().get('detail_status', 'ok.'))",
    }

    runtime_hook = {
        'hooks': [
            {
                'type': 'stmt',
                'var': 'CONFIG',
                'where': 'after',
                'code': 'CONFIG["delay"]=1.7',
            },
            {
                'type': 'line',
                'contains': ['pprint'],
                'where': 'replace',
                'code': "''",
            },
        ]
    }
    if _save_hook_enabled:
        runtime_hook['hooks'].append(save_hook)

    return runtime_hook
