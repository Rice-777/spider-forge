# -*- coding: utf-8 -*-
"""
-------------------------------------------------
File:          slice_dispensing
IDE:           PyCharm
Description:
Author:        admin
date:          2026/5/13 15:18
-------------------------------------------------
"""
def run():
    print(f"启动服务器 #{SERVER_ID} ({SERVER_IP})，列表总切片数 {MAX_SLICES}，本服务器列表切片范围 {BASE_SLICE_ID} ~ {BASE_SLICE_ID + CONCURRENCY - 1}，"
          f"详情总切片数 {DETAIL_MAX_SLICES}，本服务器详情切片范围 {DETAIL_BASE_SLICE_ID} ~ {DETAIL_BASE_SLICE_ID + DETAIL_CONCURRENCY - 1}")
    ret = {
        'server_ip': SERVER_IP,
        'list': f'{MAX_SLICES}|{BASE_SLICE_ID},{BASE_SLICE_ID + CONCURRENCY - 1}',
        'detail': f'{DETAIL_MAX_SLICES}|{DETAIL_BASE_SLICE_ID},{DETAIL_BASE_SLICE_ID + DETAIL_CONCURRENCY - 1}',
    }
    return ret


if __name__ == '__main__':
    import os
    SERVER_IPS = [ip.strip() for ip in os.environ.get('SF_SERVER_IPS', 'your-server').split(',') if ip.strip()]  # 服务器 IP 列表（SF_SERVER_IPS，逗号分隔）
    TOTAL_SERVERS = len(SERVER_IPS)  # 服务器总数
    CONCURRENCY = 10  # 每台服务器列表并发数
    DETAIL_CONCURRENCY = 5  # 每台服务器详情并发数

    # 总并发单元 = 切片总数
    MAX_SLICES = TOTAL_SERVERS * CONCURRENCY
    DETAIL_MAX_SLICES = TOTAL_SERVERS * DETAIL_CONCURRENCY
    rets = []
    for _ in range(TOTAL_SERVERS):
        SERVER_ID = _
        SERVER_IP = SERVER_IPS[SERVER_ID]
        BASE_SLICE_ID = SERVER_ID * CONCURRENCY
        DETAIL_BASE_SLICE_ID = SERVER_ID * DETAIL_CONCURRENCY
        rets.append(run())
    print(rets)
