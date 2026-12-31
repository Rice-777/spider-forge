# -*- coding: utf-8 -*-
# -------------------------------------------------
# File:          store_utils.py
# IDE:           PyCharm
# Description:   ES 连接、索引定义、写入辅助（服务端与采集子进程共用）
# Author:        Rice
# date:          2026/11/13
# -------------------------------------------------
"""Elasticsearch 的「底层零件」：连接、索引、_id 规则、时间戳。

服务端（`store_class`）和采集子进程（根目录 `platform_api.py`）都 import 这里，
所以本模块只依赖标准库 + elasticsearch，不 import 任何业务代码。

索引约定（前缀 `sf_`）：

    sf_codes     配置信息（_id = sha256(名称)，同名即同一份，天然幂等）
    sf_data_raw  采集数据（_id = sha256(https 化的 url)，**一条 url 一条文档**：
                 列表写 payload_list、详情写 payload_detail，两段在同一行上）
    sf_snippets  代码片段库（参考代码，ES 自动 _id，可同名多条）
    sf_auth      请求授权库（登录信息 / Cookie / Token 等凭据，ES 自动 _id）

**配置用「名称」当业务主键**：名称的 sha256 直接做 `_id`，所以
「列表在测试页存一次、详情再存一次」会落到同一行（各自只改自己那个字段），
而不存在按时间戳生成 id 时那种「同一个东西存成两份」的问题。
"""
from __future__ import annotations

import hashlib
import time
from datetime import datetime

import urllib3
from elasticsearch import Elasticsearch

from config import ES_KEY, ES_MAX_RETRIES, ES_TIMEOUT, ES_URL

urllib3.disable_warnings()

INDEX_CODES = 'sf_codes'
# 列表页和详情页的采集结果放在同一个索引里：一条 url 一条文档，
# 列表写 payload_list、详情写 payload_detail，天然就是一条记录的两种形态。
INDEX_DATA = 'sf_data_raw'
# 代码片段库：独立于配置/采集数据，纯参考代码（自动 _id，可同名多条）
INDEX_SNIPPETS = 'sf_snippets'
# 请求授权库：登录信息 / Cookie / Token 等由使用者自定义在代码里用（自动 _id）
INDEX_AUTH = 'sf_auth'

# ES 默认 `index.max_result_window`。`from + size` 超过它直接 400
# （`Result window is too large`），所以分页参数必须在接口层就挡掉：
# 与其让用户看到 500，不如告诉他"翻不过去，请缩小筛选范围"。
MAX_RESULT_WINDOW = 10000

# 配置快照（列表 / 详情各一份）：存 **对象**，这样能用 `config_list.engine` 这种
# 点号路径查询（"哪些配置用了 httpx"）。
#
# `dynamic: false` 是必须的，两个原因都实测过：
#   1) 全动态会给每个站点的 `data` / `fields` 子键都建 mapping
#      （一条真实配置就 13 个字段），多站点会撞 total_fields 上限；
#   2) 类型会锁死：`data` 一个站是对象、另一个站是原始字符串，
#      第二条直接 document_parsing_exception 写不进去。
# 只映射"真要筛"的几条路径，其余键只存不索引 —— 既能查，又不会被用户输入搞炸。
_CONFIG_PROPS = {
    'type': 'object',
    'dynamic': False,
    'properties': {
        'url': {'type': 'keyword', 'ignore_above': 2048},
        'method': {'type': 'keyword'},
        # 存的是内核形状的完整配置：引擎在顶层 `engine`（不是表单的 `fetch.lib`）
        'engine': {'type': 'keyword'},
        'parse': {
            'type': 'object',
            'dynamic': False,
            'properties': {'mode': {'type': 'keyword'}},
        },
    },
}

MAPPINGS = {
    INDEX_CODES: {
        'properties': {
            # 不再存 `id` 字段：外层 `_id` 就是 sha256(名称)，存两份只会不一致
            'name': {'type': 'text', 'fields': {'keyword': {'type': 'keyword'}}},
            # 生成脚本时的完整配置：列表 / 详情各一份（以前只有一个 `config_json`，
            # 列表页和详情页互相覆盖）。两条共用同一套子属性。
            'config_list': _CONFIG_PROPS,
            'config_detail': _CONFIG_PROPS,
            # 代码：列表 / 详情各一份
            'code_list': {'type': 'text', 'index': False},
            'code_detail': {'type': 'text', 'index': False},
            # 运行时注入规则（CstComposer 配置）：列表 / 详情各一份，同样是**对象**。
            # hooks 里是代码字符串 + 数组，映射它没有查询价值，所以 properties 留空、
            # 靠 dynamic:false 只存不索引 —— 既不撑爆 mapping，也不会锁死类型。
            'compose_list': {'type': 'object', 'dynamic': False},
            'compose_detail': {'type': 'object', 'dynamic': False},
            # 元信息：备注只说给人听（不索引）；标签是 keyword 数组，能 terms 查询/聚合；
            # enabled 是给"批量运行"留的开关，暂时只存不用。
            # 备注：配置页搜索要能用包含匹配（`note.keyword` 上 wildcard）
            'note': {'type': 'text', 'fields': {'keyword': {'type': 'keyword'}}},
            'tags': {'type': 'keyword'},
            'enabled': {'type': 'boolean'},
            # 采集间隔（秒，60 ~ 2592000，默认 3600）与下一次可跑时间（13 位毫秒时间戳；
            # 0 = 立即到期。列表 runner 只挑 next_run_at <= 当前时间 的启用配置）
            'interval': {'type': 'long'},
            'next_run_at': {'type': 'long'},
            'created_at': {'type': 'keyword'},
            # 「上一次成功运行」：列表入库时由 platform_api._mark_last_run() 写，格式同上
            'last_run_at': {'type': 'keyword'},
            'updated_at': {'type': 'keyword'},
            'seq': {'type': 'long'},
        }
    },
    INDEX_DATA: {
        'properties': {
            'code_id': {'type': 'keyword'},
            # 列表入库时从 sf_codes.name 带过来的配置名称快照（详情不写）：
            # 数据文档自带名字，外部程序直连 ES 也能直接认出来，不用再回查 sf_codes
            'code_name': {'type': 'keyword', 'ignore_above': 512},
            # 一条 url 一条文档：列表那次写 payload_list，详情那次写 payload_detail。
            # 两段结构一样（{fields, config}），只是来源不同 —— 排查时能分别看
            # 「这条是从哪一页列表来的」「详情是用什么请求抓的」。
            #
            # fields 下的几条要能 search / sort / 算 _id，所以显式映射成 keyword；
            # dynamic:false 让用户随便加的字段只存不索引，不会撑爆 mapping。
            'payload_list': {
                'type': 'object',
                'dynamic': False,
                'properties': {
                    'fields': {
                        'type': 'object',
                        'dynamic': False,
                        'properties': {
                            'title': {'type': 'keyword', 'ignore_above': 2048},
                            'url': {'type': 'keyword', 'ignore_above': 2048},
                            # 统一成 `YYYY-MM-DD HH:MM:SS`（keyword 可排序，字典序=时间序）
                            'date': {'type': 'keyword'},
                            'content': {'type': 'keyword', 'ignore_above': 2048},
                        },
                    },
                    # 发布时间的 13 位毫秒时间戳：给排序 / 范围查询用（数值比字符串稳）；
                    # 缺省 0（= 没日期），前端/runner 见到 0 就当"没有时间、排最后"
                    'date_ts': {'type': 'long'},
                },
            },
            'payload_detail': {
                'type': 'object',
                'dynamic': False,
                'properties': {
                    'fields': {
                        'type': 'object',
                        'dynamic': False,
                        'properties': {
                            'title': {'type': 'keyword', 'ignore_above': 2048},
                            'url': {'type': 'keyword', 'ignore_above': 2048},
                            'date': {'type': 'keyword'},
                            'content': {'type': 'keyword', 'ignore_above': 2048},
                        },
                    },
                },
            },
            # 列表首次入库时间（详情更新不会刷它）
            'created_at': {'type': 'keyword'},
            # 详情入库 / 覆盖的时间
            'updated_at': {'type': 'keyword'},
            # 详情是否被 save_detail 处理过（列表入库时写 false；save_detail 成功写 true）
            'is_detail_handled': {'type': 'boolean'},
            # 详情处理结果码：save_detail(detail_status=…) 传入，默认 'ok.'（请求+解析都正常的默认流程）；
            # 自由字符串（'skip:domain' / '404' / ...），列表入库时**不写**这个字段
            'detail_status': {'type': 'keyword'},
            # 最近一次详情处理时间（save_detail / mark_detail_status 写入）
            'detail_at': {'type': 'keyword'},
            # 开放字段（2026-12-16）：列表入库时写 {}，之后交给外部程序热更新
            # （同步标记 / 额外抽取 / 额外清洗…任何独立于本项目的状态都可以放这里）。
            # 不关 dynamic：子字段自动建映射，可以直接 term 查 meta.synced 这类路径。
            'meta': {'type': 'object', 'dynamic': True},
        }
    },
    INDEX_SNIPPETS: {
        'properties': {
            'title': {'type': 'text', 'fields': {'keyword': {'type': 'keyword'}}},
            # 代码正文只存不索引（和 sf_codes 的 code_* 一个路子）
            'content': {'type': 'text', 'index': False},
            'note': {'type': 'text'},
            'tags': {'type': 'keyword'},
            'lang': {'type': 'keyword'},
            'created_at': {'type': 'keyword'},
            'updated_at': {'type': 'keyword'},
        }
    },
    INDEX_AUTH: {
        'properties': {
            # 请求授权：name 用于展示/检索，content 使用者自己决定怎么用（只存不索引），
            # is_valid 默认 True
            'name': {'type': 'keyword', 'ignore_above': 512},
            'content': {'type': 'text', 'index': False},
            'is_valid': {'type': 'boolean'},
            'created_at': {'type': 'keyword'},
            'updated_at': {'type': 'keyword'},
        }
    },
}

_client: Elasticsearch | None = None


def get_client() -> Elasticsearch:
    """进程内单例客户端（延迟创建，import 本模块不连网）。"""
    global _client
    if _client is None:
        _client = Elasticsearch(
            hosts=[ES_URL],
            headers={'Authorization': f'ApiKey {ES_KEY}'},
            verify_certs=False,
            ssl_show_warn=False,
            request_timeout=ES_TIMEOUT,
            max_retries=ES_MAX_RETRIES,
        )
    return _client


def ensure_indices() -> None:
    """建索引（幂等）；已存在的索引补新字段。

    单节点集群：副本数固定 0，否则索引永远 yellow（副本无处安放）。

    为什么要对已存在的索引 `put_mapping`：像 `detail_status` 这种后来才加的字段，
    老索引里没有；只 create 不管它，写入后字段是动态映射（text），
    既查不准也白占分词开销。同名字段同类型重复 PUT 是合法的，所以幂等。

    **逐字段补**而不是一次提交整份：ES 里字段类型定死就改不了（比如动态映射先把它
    建成了 `text`，再想改成 `keyword` 会直接 400），只要有一个字段冲突，整份
    put_mapping 都会失败、后面的字段一个也加不上。逐字段至少能把能加的加上。
    """
    es = get_client()
    for index, mapping in MAPPINGS.items():
        if not es.indices.exists(index=index):
            es.indices.create(index=index, mappings=mapping,
                              settings={'number_of_replicas': 0})
            continue
        for field, spec in mapping['properties'].items():
            try:
                es.indices.put_mapping(index=index, properties={field: spec})
            except Exception as exc:  # noqa: BLE001  某个字段冲突不该拖累别的
                print(f'[store] {index}.{field} 补 mapping 失败（已存在的字段改不了类型）：'
                      f'{str(exc).splitlines()[0][:160]}')


def code_id_of(name: str) -> str:
    """配置信息的主键：名称的 sha256（同名 = 同一份配置，重复保存就是更新）。"""
    return hashlib.sha256((name or '').strip().encode('utf-8')).hexdigest()


def normalize_url(url: str) -> str:
    """算 `_id` 前把链接统一成 https 前缀。

    目的：`http://a.com/x` 和 `https://a.com/x` 是同一个页面，不该在库里存两份。
    只动协议，不动域名/路径/大小写（过度规范化容易把不同页面判成同一个）。
    """
    text = str(url or '').strip()
    if text.startswith('//'):                       # 协议相对地址
        text = 'https:' + text
    if text[:7].lower() == 'http://':
        text = 'https://' + text[7:]
    return text


def doc_id(url: str) -> str:
    """采集数据的 `_id`：`sha256(https 化的 url)`。

    同一个页面**全局只有一条记录**（列表和详情共用同一个 id），不再按配置区分：
    两处需要"清空/更新这条页面"时不用再按 (code_id, url) 反查。
    """
    return hashlib.sha256(normalize_url(url).encode('utf-8')).hexdigest()


def now() -> str:
    """入库时间：给人看的字符串（索引里是 keyword，不做范围查询）。"""
    return time.strftime('%Y-%m-%d %H:%M:%S')


def seq() -> int:
    """排序用序号：纳秒时间戳（和 mapping 里的 long 对齐）。"""
    return time.time_ns()


# ------------------------------------------------------------ 采集间隔（内置节流）
COLLECT_INTERVAL_DEFAULT = 3600       # 默认 1 小时（秒）
COLLECT_INTERVAL_MIN = 60             # 最小 60 秒（列表切片轮询已改为 60s 一次）
COLLECT_INTERVAL_MAX = 30 * 24 * 3600 # 最大 30 天（秒）


def now_ms() -> int:
    """当前 13 位毫秒时间戳。"""
    return int(time.time() * 1000)


def text_time_to_ms(text: str) -> int:
    """`YYYY-MM-DD HH:MM:SS`（本地时区）→ 13 位毫秒时间戳；解析不了返回 0。"""
    try:
        dt = datetime.strptime(str(text or '').strip(), '%Y-%m-%d %H:%M:%S')
        return int(time.mktime(dt.timetuple()) * 1000)
    except (ValueError, OverflowError, OSError):
        return 0


# ------------------------------------------------------------ 健康检查
#
# 每个 /api 请求都要问一句「ES 还好吗」，所以这个函数必须便宜：
#   - 1 秒内共用一次探测结果（多个请求不会各自去打 ES）
#   - 探测本身带 1.5 秒超时，ES 挂着不响应时不会把接口一起拖死
#   - ES 端口没开时是「连接被拒」，立即返回，不用等超时
_HEALTH_TTL = 1.0          # ES 正常时：1 秒内共用一次探测
_HEALTH_DOWN_TTL = 4.0     # ES 挂着时：拉长到 4 秒，否则每请求都要等一次超时
_HEALTH_TIMEOUT = 1.0      # 探测超时（别让接口跟着卡）
_health: dict = {'ok': False, 'error': '尚未探测', 'checked_at': 0.0,
                 'url': ES_URL, 'cluster': '', 'version': ''}

_probe_client: Elasticsearch | None = None


def _get_probe_client() -> Elasticsearch:
    """探测专用的独立 client。

    不跟业务共用一个连接池：ES 挂着时探测会失败，若共用，业务 client 的
    node pool 也会被打进冷却（backoff 越滚越大），等 ES 起来后还要干等几秒。
    """
    global _probe_client
    if _probe_client is None:
        _probe_client = Elasticsearch(
            hosts=[ES_URL],
            headers={'Authorization': f'ApiKey {ES_KEY}'},
            verify_certs=False,
            ssl_show_warn=False,
            request_timeout=_HEALTH_TIMEOUT,
            max_retries=0,            # 探测不重试，避免挂掉时一屏 traceback
        )
    return _probe_client


def es_health(force: bool = False) -> dict:
    """ES 是否可用。

    返回 `{ok, error, url, cluster, version, checked_at}`，不会抛异常——
    调用方只看 ok。ES 从「挂」变「活」时会顺手补一次建索引（幂等），
    否则先起应用、后起 ES 的话，索引没人建，所有写入都会失败。
    """
    global _health
    mono = time.monotonic()
    ttl = _HEALTH_TTL if _health['ok'] else _HEALTH_DOWN_TTL
    if not force and mono - _health['checked_at'] < ttl:
        return _health

    was_ok = _health['ok']
    try:
        info = _get_probe_client().options(request_timeout=_HEALTH_TIMEOUT).info()
        _health = {
            'ok': True, 'error': '', 'checked_at': mono, 'url': ES_URL,
            'cluster': info.get('cluster_name', ''),
            'version': (info.get('version') or {}).get('number', ''),
        }
        if not was_ok:
            try:
                ensure_indices()
            except Exception:  # noqa: BLE001  建索引失败不影响「ES 活着」这个判断
                pass
    except Exception as exc:  # noqa: BLE001  探测本身绝不往上抛
        _health = {'ok': False, 'error': _short_error(exc), 'checked_at': mono,
                   'url': ES_URL, 'cluster': '', 'version': ''}
    return _health


def _short_error(exc: Exception) -> str:
    """把 ES 客户端那串又长又绕的异常压成一句话。"""
    text = (str(exc) or exc.__class__.__name__).strip().splitlines()[0]
    low = text.lower()
    if 'refused' in low or 'failed to establish' in low or 'connectionerror' in low:
        return f'连不上 {ES_URL}（服务没启动？）'
    if 'timed out' in low or 'timeout' in low:
        return f'连接 {ES_URL} 超时（服务没启动或卡住了）'
    if '401' in text or 'security_exception' in text:
        return '认证失败（ApiKey 不对或已失效）'
    return text[:180]

