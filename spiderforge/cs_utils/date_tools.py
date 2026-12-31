"""
-------------------------------------------------
File:          date_tools
IDE:           PyCharm
Description:   时间解析/转换（入库校验/生成脚本用；顶层只依赖标准库）
Author:        rice
date:          2026/12/3 10:30
-------------------------------------------------
"""
import re
import time
from datetime import datetime

# `2026-01-02` / `2026-01-02 09` / `2026-01-02 09:30` 都接受（补全到秒）
_FORMATS = ('%Y-%m-%d %H:%M:%S', '%Y-%m-%d %H:%M', '%Y-%m-%d %H', '%Y-%m-%d')
# 纯数字：10 位按秒、13 位按毫秒（都是"Unix 时间戳"，按本机时区还原）
_TS_SCALE = {10: 1, 13: 1000}
# 时间尾巴上的时区：`+08:00` / `Z` / `UTC`（`2026-01-02 09:30:00+08:00` 这种）
_TZ_TAIL = re.compile(r'\s*(?:Z|UTC|GMT|[+-]\d{2}:?\d{2})$', re.I)
_SPACES = re.compile(r'\s+')
# 中文日期里常带空格（`2026 年 11 月 3 日`），替换成 `-` 后要把横杠两边的空格收掉
_SPACE_DASH = re.compile(r'\s*-\s*')


def _from_timestamp(text):
    """纯数字时间戳 → datetime（10 位秒 / 13 位毫秒），其余返回 None。"""
    if not text.isdigit():
        return None
    scale = _TS_SCALE.get(len(text))
    if not scale:
        return None
    try:
        return datetime.fromtimestamp(int(text) / scale)
    except (OverflowError, OSError, ValueError):
        return None


def _from_iso(text):
    """ISO 8601（`2026-01-02T09:30:00`、带 `+08:00` / `Z`）→ datetime，失败返回 None。

    带时区的先换算到**本机时区**再格式化：库里统一是本地时间，混时区会让排序错位。
    """
    if 'T' not in text.upper():
        return None
    try:
        dt = datetime.fromisoformat(text.replace('Z', '+00:00'))
    except ValueError:
        return None
    if dt.tzinfo is not None:
        dt = dt.astimezone().replace(tzinfo=None)
    return dt


def convert_to_standard_time(_time_str):
    """把站点上的各种时间写法统一成 `%Y-%m-%d %H:%M:%S`，解析不出来抛 `ValueError`。

    认这几种（其余一律抛，**不猜**：猜年份会把 2016 年的文章标成 2026 年）：

        2026-01-02 / 2026-01-02 09 / 2026-01-02 09:30 / 2026-01-02 09:30:00
        2026/1/2、2026.1.2、2026年1月2日（后面可带时分秒）
        2026-01-02T09:30:00、2026-01-02T09:30:00+08:00、…Z
        10 位（秒）/ 13 位（毫秒）时间戳

    2026-12-14 修的三处：
    - 原来 `if '.' in …: replace('/', '.')` 是笔误（`/` 已被换成 `-`，这行等于没执行），
      `2026.01.02` 一直解析不了；现在是 `.` → `-`；
    - 原来只 `strip(':')`，`" 2026-01-02 "` 会直接抛；现在先 strip 空白；
    - 补了 ISO / 时区 / 10、13 位时间戳（站点用 `data-timestamp` 很常见）。
    """
    text = str(_time_str if _time_str is not None else '').strip().strip(':').strip()
    if not text:
        raise ValueError('时间是空的')

    dt = _from_timestamp(text)
    if dt is None:
        dt = _from_iso(text)

    if dt is None:
        # 中文 / 斜杠 / 点号都归一到 `-`；`T` 当空格；时区尾巴去掉
        text = (text.replace('年', '-').replace('月', '-').replace('日', ' ')
                    .replace('/', '-').replace('.', '-').replace('T', ' '))
        text = _TZ_TAIL.sub('', text)
        text = _SPACES.sub(' ', text).strip()
        text = _SPACE_DASH.sub('-', text)      # `2026 年 11 月 3 日` → `2026-11-3`
        for fmt in _FORMATS:
            try:
                dt = datetime.strptime(text, fmt)
                break
            except ValueError:
                continue

    if dt is None:
        raise ValueError(f'无法解析的时间格式: {_time_str!r}')
    return dt.strftime('%Y-%m-%d %H:%M:%S')


def date_to_date_ts(_data):
    """`%Y-%m-%d %H:%M:%S` → 13 位毫秒时间戳（long，给 ES 排序 / 范围查询用）。

    按**本机时区**换算（容器里 `TZ=Asia/Shanghai`，和库里存的时间同一套口径）；
    解析不了抛 `ValueError`，和 `convert_to_standard_time` 一致。

    用 `time.mktime` 而不是 `datetime.timestamp()`：Windows 上后者对 1970-01-02 之前的
    本地时间直接抛 `OSError: [Errno 22]`（默认值正好是 1970-01-01 08:00:00，实测踩到）。
    """
    text = str(_data if _data is not None else '').strip()
    dt = datetime.strptime(text, '%Y-%m-%d %H:%M:%S')
    try:
        return int(time.mktime(dt.timetuple()) * 1000)
    except (OverflowError, OSError):        # 别的平台/极端年份：退回 timestamp()
        return int(dt.timestamp() * 1000)
