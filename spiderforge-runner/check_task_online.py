# -*- coding: utf-8 -*-
import json
import logging
import os
import sys
import time

import requests

RUNNER_DIR = os.path.abspath(os.path.dirname(__file__))
PROCESS_NAMES = ('run_list_online', 'run_detail_online')
WARNING_NUM = 7
SEND_MSG_ENABLED = True

logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s-%(filename)s-[line:%(lineno)d]-%(levelname)s: %(message)s',
    datefmt='%Y-%m-%d %H:%M:%S',
)
logger = logging.getLogger(__name__)

TASKS_CMD = {
    'run_list_online': 'nohup python3 -u run_list_online.py {max_slice} {slice_id} > list_{slice_id}_{t}.log 2>&1 &',
    'run_detail_online': 'nohup python3 -u run_detail_online.py {max_slice} {slice_id} > detail_{slice_id}_{t}.log 2>&1 &',
}


def get_slice_id(_name, _data):
    return _data.split(f'{_name}.py')[-1].split()[-1]


def get_current_process():
    return os.popen('ps -ef|grep python').readlines()


def send_msg(_msg):
    """企业微信通知（可选）：配了 SF_QYWX_CORPID / SF_QYWX_CORPSECRET 才发，否则跳过。"""
    corpid = os.environ.get('SF_QYWX_CORPID', '').strip()
    corpsecret = os.environ.get('SF_QYWX_CORPSECRET', '').strip()
    agentid = os.environ.get('SF_QYWX_AGENTID', '1000002').strip() or '1000002'
    if not corpid or not corpsecret:
        logger.info('未配置企微通知（SF_QYWX_CORPID / SF_QYWX_CORPSECRET），跳过发送: %s', _msg)
        return
    access_url = f'https://qyapi.weixin.qq.com/cgi-bin/gettoken?corpid={corpid}&corpsecret={corpsecret}'
    access_token = requests.get(access_url, timeout=15).json().get('access_token', '')
    data = {
        'touser': '@all',
        'msgtype': 'text',
        'agentid': int(agentid),
        'text': {'content': _msg},
    }
    try:
        msg = requests.post(
            f'https://qyapi.weixin.qq.com/cgi-bin/message/send?access_token={access_token}',
            data=json.dumps(data),
            timeout=15,
        ).json()['errmsg']
    except Exception as e:
        msg = f'send_msg error with: {str(e)}'
    logger.info(msg)


def restart_task(_dead_name, _index, _max_slice, _tasks_count):
    name, slice_id = _dead_name.split('>')
    _tasks_count[_index] += 1
    cmd = TASKS_CMD[name].format(max_slice=_max_slice, slice_id=slice_id, t=int(time.time()))
    logger.info(f'execute: {cmd}')
    logger.info(_tasks_count)
    os.system(cmd)
    logger.info('*' * 77)
    time.sleep(1)


def check_task(_tasks, _task_max_slices, _tasks_count):
    task_list = []
    for line in get_current_process():
        for name in PROCESS_NAMES:
            if f'{name}.py' in line:
                task_list.append(f'{name}>{get_slice_id(name, line)}')

    for task in _tasks:
        if task in task_list:
            continue
        index = _tasks.index(task)
        if _tasks_count[index] > WARNING_NUM:
            msg = f'{time.strftime("%Y-%m-%d %H:%M:%S")}: {task}'
            if SEND_MSG_ENABLED:
                for num in range(3):
                    send_msg(msg)
                    time.sleep(1)
            else:
                logger.info(f'send msg: {msg}')
            _tasks_count[index] = -1
        else:
            restart_task(task, index, _task_max_slices[task], _tasks_count)


def parse_slice_config(slice_config):
    max_slice, slice_range = slice_config.split('|')
    start, end = map(int, slice_range.split(','))
    return max_slice, range(start, end + 1)


def main():
    assert len(sys.argv) == 3 and sys.argv[1] and sys.argv[2], 'error: list/detail slice_config'
    slice_configs = {
        'run_list_online': sys.argv[1],
        'run_detail_online': sys.argv[2],
    }

    tasks = []
    task_max_slices = {}
    for name in PROCESS_NAMES:
        max_slice, slice_ids = parse_slice_config(slice_configs[name])
        for slice_id in slice_ids:
            task = f'{name}>{slice_id}'
            tasks.append(task)
            task_max_slices[task] = max_slice
    tasks_count = [0 for _ in tasks]

    os.chdir(RUNNER_DIR)
    while True:
        check_task(tasks, task_max_slices, tasks_count)
        time.sleep(77)


if __name__ == '__main__':
    main()
