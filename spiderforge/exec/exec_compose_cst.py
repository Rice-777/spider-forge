# -*- coding: utf-8 -*-
# -------------------------------------------------
# File:          exec_compose_cst.py
# IDE:           PyCharm
# Description:   代码拼装：code + config → 注入后的代码（libcst 版，纯函数）
# Author:        Rice
# date:          2026/11/30
# -------------------------------------------------
"""代码拼装（纯函数，不存储、不落盘）。

    compose(code, config, params) -> {lines, code, stats, warnings}

`config` 就是 CstComposer 的配置本身（`hooks` / `header` / `strict` / `blank`），
本模块不往里加任何键；唯一做的事是把 hook `code` 里的 `{占位符}` 用 `params`
换成字面量，然后原样交给 CstComposer。

不做的事（都是有意的）：
  - 不猜锚点：插在哪由 `compose_ops.py` 里写死的 hook 决定；
  - 不跳过 hook：缺参数报错，不悄悄少插几条；
  - 不保证幂等：重复把注入过的代码再 compose 会插两份（纯函数，按 config 照做）。

改的是语法树节点，不是文本 —— 缩进不用算，插在 for 里不会跑到循环外，
注释 / 空行 / 引号风格原样保留，没改的地方逐字节不变。
"""
from __future__ import annotations

import difflib
import warnings

import libcst as cst

from compose_ops import render
from exec.vendor.cst_composer import CstComposer

KIND_ORIG = 'orig'     # 原代码
KIND_ADD = 'add'       # 平台新增
KIND_MOD = 'mod'       # 原行被改写


# --------------------------------------------------------------------------- #
# 应用
# --------------------------------------------------------------------------- #
def _apply(code: str, config: dict) -> tuple[str, list[str]]:
    """跑 CstComposer，把它的 UserWarning 收回来当 warnings 返回。

    **hook 没命中时默认是抛 `ValueError`，不是 warn**（`strict` 默认 True，见
    `cst_composer._report_missed`），这个异常会一路抛给调用方。
    只有配置里显式写了 `strict: False`（config 级或单条 hook 级）才会降级成
    `warnings.warn` —— 这时候这里收的就是那种 warning，别让它只打到服务端日志
    （前端看不到「这条规则一条都没匹配上」，等于静默失败）。

    一句话：**想批量跑不同文件、允许某条 hook 不命中，才写 `strict: False`；
    默认情况下没命中就是错，代码不会"照跑"。**
    """
    with warnings.catch_warnings(record=True) as record:
        warnings.simplefilter('always')
        try:
            out = CstComposer(code)(config)
        except cst.ParserSyntaxError as exc:      # 注意：它不继承 ValueError
            raise ValueError(f'代码有语法错误（第 {exc.editor_line} 行附近），'
                             f'无法注入；先把代码改到能运行再试') from exc
        caught = list(record)
    return out, [str(item.message).strip().splitlines()[0] for item in caught]


def _source_of(text: str) -> str:
    """给前端高亮用的来源标签（纯展示，不影响注入结果）。"""
    line = text.strip()
    if line.startswith('from platform_api import'):
        return '注入 import'
    if 'save_rows(' in line:
        return '入库(逐页)'
    if 'save_detail(' in line:
        return '入库'
    if line.startswith('urls ='):
        return '实时地址'
    return '平台注入'


# --------------------------------------------------------------------------- #
# 行级差异
# --------------------------------------------------------------------------- #
def _diff(old: str, new: str) -> tuple[list[dict], int, int]:
    """按行对齐，标出 orig / add / mod（删掉的行不渲染，和旧版一致）。

    `added` 只数**真正多出来的行**：`replace` 块里和旧行一一对应的算"改写"，
    超出的才算"新增"。注入就是这么发生的 —— 锚点那一行被整块替换掉，
    以前把替换出来的行全记成"改写"，于是「入库」永远报"平台新增 0 行"，
    看起来像没注入成功。现在报的是 1 行标记 → 1 行改 + 2 行新增。
    """
    a, b = old.split('\n'), new.split('\n')
    rows: list[dict] = []
    added = modified = 0
    matcher = difflib.SequenceMatcher(None, a, b, autojunk=False)
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag == 'equal':
            rows.extend({'text': text, 'kind': KIND_ORIG, 'source': ''}
                        for text in a[i1:i2])
        elif tag == 'insert':
            for text in b[j1:j2]:
                rows.append({'text': text, 'kind': KIND_ADD, 'source': _source_of(text)})
                added += 1
        elif tag == 'replace':
            # 行"kind"仍是 mod（版式不变），但计数按「一对一 = 改写，多出来 = 新增」算
            for text in b[j1:j2]:
                rows.append({'text': text, 'kind': KIND_MOD, 'source': _source_of(text)})
            overlap = min(i2 - i1, j2 - j1)
            modified += overlap
            added += (j2 - j1) - overlap
        # delete：原行被整条换掉了，新行已经在 replace 里，不重复渲染
    return rows, added, modified


def _result(old: str, new: str, warns: list[str]) -> dict:
    """没改动时 _diff 会整篇返回 orig 行、计数全 0，和「原样返回」是同一种结果，
    所以不用为无改动单独走一条分支。"""
    rows, added, modified = _diff(old, new)
    return {'lines': rows, 'code': new, 'warnings': warns,
            'stats': {'added': added, 'modified': modified, 'total': len(rows)}}


# --------------------------------------------------------------------------- #
# 对外入口
# --------------------------------------------------------------------------- #
def _check_compiles(code: str) -> None:
    """注入完必须还能编译。

    CstComposer 保证语法树合法，但「合法地插错了位置」它管不了（比如把
    `if paging_stop(): break` 插到循环外）。与其等子进程跑到那行才报
    `SyntaxError`，不如在这里拦下来说清是第几行。
    """
    try:
        compile(code, '<compose>', 'exec')
    except SyntaxError as exc:
        line = (exc.text or '').strip()[:100]
        raise ValueError(
            f'注入后的代码无法编译（第 {exc.lineno} 行：{exc.msg}）'
            + (f'｜该行内容：{line}' if line else '')
            + '。多半是锚点插到了不该插的位置（例如 `break` 落到了循环外）。'
              '如果是手写代码（没有逐页 for 循环），请把操作选成「无」，在代码里自己调 '
              'save_rows(...)；否则请检查代码结构后重试。') from exc
    except ValueError as exc:      # 源码里含空字节之类，compile 直接抛 ValueError
        raise ValueError(f'注入后的代码无法编译：{exc}') from exc


def compose(code: str, config: dict | None = None, params: dict | None = None) -> dict:
    """`code + config` → `{lines, code, stats, warnings}`。

    config 为空时**逐字节原样返回** —— 前端据此判断「将执行编辑框原文」。
    params 只用于替换 config 里的占位符，不进 config。
    """
    text = (code or '').replace('\r\n', '\n').replace('\r', '\n')
    if not config:
        return _result(text, text, [])

    # config 必须是原样交给 CstComposer 的那份：多余键一律拒绝。
    # 这里单独查一遍，是因为 op 里通常写了 strict=False，CstComposer 自己就不报未知键了
    # —— 而「把 params 之类塞进 config」正是要挡的用法。
    unknown = {key for key in config if not str(key).startswith('_')} - CstComposer.CONFIG_KEYS
    if unknown:
        raise ValueError(f'config 有 {sorted(unknown)} 不是 CstComposer 的字段；'
                         f'只认 {sorted(CstComposer.CONFIG_KEYS)}。'
                         f'运行时参数请放在请求的 params 里，不要塞进 config')

    body = render(config, params)           # 只替换占位符，config 其余部分原样交给 CstComposer
    new, warns = _apply(text, body)
    if new != text:
        _check_compiles(new)
    return _result(text, new, warns)
