"""
-------------------------------------------------
File:          detail_tools
IDE:           PyCharm
Description:   详情解析辅助（生成详情脚本用；顶层只依赖标准库）
Author:        rice
date:          2026/12/22
-------------------------------------------------
"""


def parse_detail(_config, _content):
    """详情模板专用：解析一条详情记录并给出 detail_status，返回 `(row, detail_status)`。

    把生成模板里的「解析兜底 + content 状态判定」收在这里，模板只保留流程：

    - 请求失败（`is_error(content)`）：不再拿错误哨兵去解析，返回兜底行 + 状态码 = 哨兵原文；
    - 解析报错 / 一条记录都没产出：兜底行 `{'fields': {}, 'config': CONFIG}`；
    - 否则取第一条记录，并只按详情约定字段 `content` 判定状态：
      - 没配 content 字段 → `ContentError: not configured`
      - 配了但没命中（None）→ `ParserError: <expr>`
      - 命中但空串/空白/[] → `ContentError: no valid data`
      - 其余 → `ok.`

    注意：旧详情模板里的等价逻辑保持可用，本函数只给新生成的详情脚本用；
    `forge_core` 延迟导入，保持本文件只依赖标准库的定位。
    """
    from forge_core import build_parser, is_error

    row = {'fields': {}, 'config': _config}
    if is_error(_content):
        return row, _content
    try:
        row = next(build_parser(_config)(_content))
    except Exception:  # noqa: BLE001 —— 单条详情失败也要走保存/记录状态，不能崩
        pass

    if not isinstance(row, dict):
        row = {'fields': {}, 'config': _config}
    fields = row.get('fields')
    fields = fields if isinstance(fields, dict) else {}
    cfg = row.get('config')
    cfg = cfg if isinstance(cfg, dict) else (_config if isinstance(_config, dict) else {})

    content_field = next((f for f in (cfg.get('fields') or [])
                          if f.get('name') == 'content'), None)
    content_value = fields.get('content')
    if content_field is None:
        detail_status = 'ContentError: not configured'
    elif content_value is None:
        detail_status = 'ParserError: ' + str(content_field.get('expr') or '')
    elif content_value == [] or (isinstance(content_value, str)
                                 and not content_value.strip()):
        detail_status = 'ContentError: no valid data'
    else:
        detail_status = 'ok.'
    return row, detail_status
