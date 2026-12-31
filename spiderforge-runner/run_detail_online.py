"""
-------------------------------------------------
File:          run_detail
IDE:           PyCharm
Description:
Author:        rice
date:          2026/12/11 10:14
-------------------------------------------------
"""
import sys
import time

import utils


def run(_slice_id, _max_slice):
    ret_tasks = utils.get_task_by_slice(_slice_id=_slice_id, _max_slice=_max_slice, _type='detail')
    print(len(ret_tasks), len(ret_tasks) * _max_slice, len(ret_tasks) * _slice_id)
    if ret_tasks:
        for _ in ret_tasks:
            tasks = utils.get_task_by_code_ids(_code_ids=_)
            for task in tasks:
                code_info = utils.get_task_by_id(task['code_id'], 'detail')
                compose_code = utils.util_compose(code_info['code_detail'], code_info.get('compose_detail') or {},
                                                  {'detail_url': task['payload_list']['fields']['url']})
                compose_code = utils.util_compose(compose_code, utils.get_detail_run_time_hook())
                print(task['payload_list']['fields'], code_info['name'], task['_id'])
                utils.execute(compose_code, data_id=task['_id'])
                print('*' * 30, time.strftime('%Y-%m-%d %H:%M:%S'), '*' * 30)


if __name__ == '__main__':
    max_slice = 0
    slice_id = 0

    if len(sys.argv) == 3:
        max_slice = int(sys.argv[1])
        slice_id = int(sys.argv[2])

    assert max_slice, 'error: max_slice'
    # assert slice_id, 'error: slice_id'

    while True:
        run(_slice_id=slice_id, _max_slice=max_slice)
        time.sleep(37)
