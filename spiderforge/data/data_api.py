# -*- coding: utf-8 -*-
# -------------------------------------------------
# File:          data_api.py
# IDE:           PyCharm
# Description:   采集数据接口（一条 url 一条文档：列表 + 详情）
# Author:        Rice
# date:          2026/11/13
# -------------------------------------------------
"""采集数据的查询接口（只读为主）。

写数据发生在执行子进程里（`platform_api.save_rows / save_detail`），
所以这里没有「新增一行」的接口。

列表页和详情页的结果在**同一个索引** `sf_data_raw` 里：一条 url 一条文档，
列表那次写 `payload_list`、详情那次写 `payload_detail`，天然就是一条记录的两种形态。
所以「列表数据 / 详情数据」两个 tab 合并成了「采集数据」一个。

唯一的写入口是**详情处理状态**：详情入库时子进程直接写同一个文档的 `is_detail_handled` /
`detail_status`；外部脚本也可以用 `POST /api/data/{id}/detail-status` 手动改或重置为未处理。
"""
from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel

import paging
from store import store
from store.store_utils import INDEX_DATA

data_router = APIRouter(prefix='/api', tags=['data'])


class DetailStatusIn(BaseModel):
    """详情处理状态（两个字段都可选，只改传入的）。

    `is_detail_handled`：是否被 save_detail 处理过；传 False 视为「重置为未处理」，
    会顺带清空 detail_status / detail_at。
    `detail_status`：处理结果码（自由字符串，默认流程是 'ok.'）。
    """

    is_detail_handled: bool | None = None
    detail_status: str | None = None


@data_router.get('/trends', summary='采集趋势（近 N 天配置新增 / 列表入库 / 详情入库）')
async def trends(end: str = '', days: int = Query(30, ge=1, le=90)) -> dict:
    """首页「采集趋势」用：返回近 `days` 天（默认 30，以 `end` 为最后一天）的每日计数。

    `end` 空 = 今天（按项目落库时间/本机时间），格式 `YYYY-MM-DD`；非法日期 400。
    """
    try:
        return store.daily_trends(end, days)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@data_router.get('/data', summary='采集数据（一条 url 一行，可按配置 / 处理状态 / 状态码 / 异常 / 日期筛）')
async def list_data(code_id: str | None = None, keyword: str = '',
                    limit: int = Query(100, ge=1, le=paging.LIMIT_MAX),
                    offset: int = Query(0, ge=0),
                    detail_status: str = '',
                    date: str = '',
                    publish_date: str = '',
                    detail_date: str = '',
                    handled: Literal['', '0', '1'] = '',
                    abnormal: Literal['', '1'] = '') -> dict:
    paging.window(limit, offset, '采集数据')
    try:
        return store.list_data(code_id, keyword, limit, offset, detail_status, date,
                               handled, abnormal, publish_date, detail_date)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@data_router.get('/data/{data_id}', summary='单条采集数据（详情运行页取链接用）')
async def get_data(data_id: str) -> dict:
    row = store.get_data(data_id)
    if not row:
        raise HTTPException(404, '记录不存在')
    return row


@data_router.get('/data/{data_id}/doc', summary='ES 里的原始文档（这一条）')
async def get_data_doc(data_id: str) -> dict:
    """返回 `{found, index, id, version, source}`。

    数据页「查看」弹窗下半部分用它：想看 payload_list / payload_detail / meta
    到底存成什么样，不用开 kibana。
    """
    doc = store.get_raw(INDEX_DATA, data_id)
    if not doc.get('found'):
        raise HTTPException(404, '记录不存在')
    return doc


@data_router.post('/data/{data_id}/detail-status',
                  summary='手动改某条的详情处理状态（is_detail_handled / detail_status）')
async def set_detail_status(data_id: str, payload: DetailStatusIn) -> dict:
    if not store.get_data(data_id):
        raise HTTPException(404, '记录不存在')
    return store.set_detail_status(data_id, payload.is_detail_handled, payload.detail_status)
