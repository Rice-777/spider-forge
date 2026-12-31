# -*- coding: utf-8 -*-
# -------------------------------------------------
# File:          compose_ops.py
# IDE:           PyCharm
# Description:   后端默认的「额外操作」配置：拼装时往哪插什么
# Author:        Rice
# date:          2026/11/30
# -------------------------------------------------
"""拼装用的「额外操作」配置。**这是唯一需要改的地方**，改完重启服务生效。

原则：`config` 就是**最原始、直接交给 CstComposer 的那份配置** ——
只有 `hooks` / `header` / `strict` / `blank`，不含任何平台自定义键。
平台在 compose 时只做一件事：把 hook `code` 里的 `{占位符}` 换成字面量，
然后原样喂给 CstComposer。没有语义映射、没有锚点猜测、没有自动跳过。

所以：**想调 strict / repeat / overwrite，就改下面 hooks 里那行代码的参数**。
页面上不提供任何输入框，也不用重新生成脚本。

    'code': 'save_rows(page_rows, strict=False, overwrite=False, repeat=1)'

    strict=False    -> 默认：能修就修（缺字段补默认值 / 坏行跳过），整轮继续跑
    strict=True     -> 有一条数据不合格（或被填默认值）就整页不入、中断整轮
    overwrite=True  -> 库里已存在的记录也重写（默认跳过）
    repeat=-1       -> 翻页一直翻到底（默认连续 1 页没新增就停）

每个 op 的字段（**顺序就是下拉顺序，第一个是默认选中的那个**）：

    label      下拉里显示的名字
    kind       list / detail —— 前端按页面类型筛选
    note       鼠标悬停提示
    config     原样的 CstComposer 配置

没有 id：前端按下标取值，也不认识任何具体操作。想改默认项就调整顺序。

锚点怎么写：

    生成器在脚本里**固定留两行标记**，hook 用 `line` + `contains` 把它们整行换掉：

        '*******import*******'    导入区之后、CONFIG 之前
        '*******save*******'      保存点（列表在翻页循环里，详情在 row 之后）

    标记是**字符串字面量、不是注释** —— `strip_comments()` 会删注释和模块 docstring，
    但不会删表达式语句，所以不勾「保留注释」时标记也还在，hook 照样命中。
    好处是**不依赖任何业务变量名**：改模板、换引擎、变量改名，锚点都不动。

    **这里只写 CstComposer 的合法字段**（hooks / header / strict / blank，以及
    hook 的 type / contains / where / code / nth …）。平台不往 config 里加任何自定义键，
    所以这份 config 拿去单独调 `compose()`（见 `forge_kit.py`）同样成立。

占位符：

    hook 的 code 里可以写 `{detail_url}` / `{data_id}` / `{code_id}` / `{name}`，
    compose 时替换成对应的 **Python 字面量**（字符串带引号，不会拼出可执行代码）。
    请求里没给这个值就直接报错（不静默跳过）——「缺参数」应该当场看见，
    而不是跑到第 1 页才发现 `urls` 还是老地址。
    用了哪些占位符会随接口下发（`needs`），前端据此决定显示哪个输入框。

注意 CstComposer 的两个脾气：
    1. hook 的 `code` 里**前导注释会被丢掉**，注释只能挂行尾（下面就是这么写的）；
    2. 重复把已经注入过的代码再 compose 一次会插两份 —— 纯函数，按 config 照做，
       没有幂等保护（前端每次都从编辑框原文拼装，不会触发）。
"""
from __future__ import annotations

import json
from typing import Any

from config import MARK_IMPORT, MARK_SAVE

# 能在 code 里当占位符用的运行时字段（只有这些会被替换，`{page_no}` 这类 f-string 不受影响）
RUNTIME_KEYS = ('detail_url', 'data_id', 'code_id', 'name')

# ---------------------------------------------------------------------------
# 锚点常量
# ---------------------------------------------------------------------------
# 裸文本定义在 config.py（生成器那边补引号写成字符串字面量），这里直接引用。
# `contains` 匹配的是"这一行里有没有它"，带不带引号都能命中。
#
# 这是**纯 CstComposer 配置**（`contains` + `where` 都是它的合法字段），
# 平台不往里加任何自己的键 —— 这一份 config 拿去单独调 `compose()` 也原样成立。

save_str = '''
# strict=严格校验 / overwrite=覆盖已有 / repeat=连续几页没新增就停（-1 不限）
save_rows(page_rows, strict=False, overwrite=False, repeat=1, before_save=globals().get('before_save'))
if paging_stop():
    break
'''

OPS: tuple[dict[str, Any], ...] = (
    # ------------------------------------------------------------------ 列表
    {
        'label': '无',
        'kind': 'list',
        'note': '默认什么也不注入',
        'config': {},
    },
    {
        'label': '入库',
        'kind': 'list',
        'note': '每采完一页写一次库；翻页连续没新增就停。strict / overwrite / repeat 在 hooks 的 code 里',
        'config': {
            'hooks': [
                {
                    'type': 'line',
                    'contains': [MARK_IMPORT],
                    'where': 'replace',
                    'code': 'from platform_api import save_rows, paging_stop',
                },
                {
                    'type': 'line',
                    'contains': [MARK_SAVE],
                    'where': 'replace',
                    'code': save_str,
                },
                {
                    'type': 'line',
                    'contains': ['before_save(row)'],
                    'where': 'replace',
                    'code': "''"
                },
            ],
        },
    },
    # ------------------------------------------------------------------ 详情
    {
        'label': '无',
        'kind': 'detail',
        'note': '不注入，直接用代码里 CONFIG.url 那个地址跑',
        'config': {},
    },
    {
        'label': '实时详情',
        'kind': 'detail',
        'note': '把 CONFIG 里的地址换成页面上的「详情 URL」，只跑不存',
        'config': {
            'hooks': [
                # 详情模板只抓 CONFIG['url'] 这一个地址：改它就等于"跑这条记录"
                {
                    'type': 'value',
                    'path': "CONFIG['url']",
                    'code': '{detail_url}',
                    'where': 'replace',
                },
            ],
        },
    },
    {
        'label': '实时详情+入库',
        'kind': 'detail',
        'note': '在「实时详情」的基础上再注入 save_detail(...)',
        'config': {
            'hooks': [
                {
                    'type': 'line',
                    'contains': [MARK_IMPORT],
                    'where': 'replace',
                    'code': 'from platform_api import save_detail',
                },
                {
                    'type': 'value',
                    'path': "CONFIG['url']",
                    'code': '{detail_url}',
                    'where': 'replace',
                },
                {
                    'type': 'line',
                    'contains': [MARK_SAVE],
                    'where': 'replace',
                    # overwrite=覆盖已有详情（默认 False：库里有的跳过）
                    # 结果码取 run() 里的局部变量 detail_status（默认 'ok.'，请求失败/解析未命中会改写它）
                    'code': ("save_detail(row, overwrite=False, before_save=globals().get('before_save'), "
                             "detail_status=locals().get('detail_status', 'ok.'))"),
                },
                {
                    'type': 'line',
                    'contains': ['before_save(row)'],
                    'where': 'replace',
                    'code': "''"
                },
            ],
        },
    },
)


# --------------------------------------------------------------------------- #
# 查询
# --------------------------------------------------------------------------- #
def needs(op: dict[str, Any]) -> list[str]:
    """这个 op 的 config 里用到了哪些运行时占位符。

    给前端用：要显示哪个输入框、请求里要带哪些 params，全看这个 ——
    前端不需要认识任何具体的操作或字段名。
    """
    text = json.dumps(op.get('config') or {}, ensure_ascii=False)
    return [key for key in RUNTIME_KEYS if '{' + key + '}' in text]


def for_kind(kind: str) -> list[dict[str, Any]]:
    """给前端：只列这个页面类型能用的操作（config 原样带出去，前端要原样带回来）。"""
    return [{**op, 'needs': needs(op)} for op in OPS if op.get('kind') in (kind, None)]


# --------------------------------------------------------------------------- #
# 占位符
# --------------------------------------------------------------------------- #
def _render_text(text: str, params: dict[str, Any], where: str) -> str:
    """替换占位符；缺参数直接报错（不静默跳过、不产出半成品代码）。"""
    for key in RUNTIME_KEYS:
        token = '{' + key + '}'
        if token not in text:
            continue
        if key not in params:
            raise ValueError(f'{where} 里用了 {token}，但请求没带这个参数（见 config.params）')
        value = params[key]
        # repr 而不是 f-string 直接拼：地址里有引号 / 反斜杠也拼不出可执行代码
        literal = str(value) if isinstance(value, bool) else repr(value)
        text = text.replace(token, literal)
    return text


def render(config: dict[str, Any] | None,
           params: dict[str, Any] | None = None) -> dict[str, Any]:
    """把 config 里的占位符换成字面量，返回一份可以直接交给 CstComposer 的配置。

    只替换 `hooks[].code` 和顶层 `header`（CstComposer 的 hook 不支持 header），
    **其余键原样不动、也不增删** —— 保证交给 CstComposer 的就是 op 里写的那份。
    """
    values = dict(params or {})
    out = dict(config or {})
    hooks = out.get('hooks')
    if hooks is not None and not isinstance(hooks, list):
        raise ValueError('config.hooks 必须是数组')

    if 'header' in out:
        out['header'] = _render_text(str(out['header']), values, 'config.header')

    kept: list[dict[str, Any]] = []
    for index, hook in enumerate(hooks or []):
        if not isinstance(hook, dict):
            raise ValueError(f'config.hooks[{index}] 必须是对象')
        item = dict(hook)
        if 'code' in item:
            item['code'] = _render_text(str(item['code']), values, f'hooks[{index}].code')
        kept.append(item)
    if hooks is not None:
        out['hooks'] = kept
    return out
