"""
-------------------------------------------------
File:          run_list
IDE:           PyCharm
Description:
Author:        rice
date:          2026/12/10 15:31
-------------------------------------------------
"""
import sys
import time

import utils


def run(_slice_id, _max_slice):
    ret_tasks = utils.get_task_by_slice(_slice_id=_slice_id, _max_slice=_max_slice, _type='list')
    print(len(ret_tasks), len(ret_tasks) * _max_slice, len(ret_tasks) * _slice_id)
    if ret_tasks:
        for _ in ret_tasks:
            _id, name = _[0], _[1]
            print(name, _id)
            task = utils.get_task_by_id(_id, 'list')
            compose_code = utils.util_compose(task['code_list'], task.get('compose_list') or {})
            compose_code = utils.util_compose(compose_code, utils.get_list_run_time_hook())

            try:
                utils.execute(compose_code, code_id=_id, timeout=utils.time_out)
            finally:
                utils.mark_next_run(_id, task.get('interval'))
            print("*" * 30, time.strftime("%Y-%m-%d %H:%M:%S"), "*" * 30)


if __name__ == "__main__":
    max_slice = 0
    slice_id = 0

    if len(sys.argv) == 3:
        max_slice = int(sys.argv[1])
        slice_id = int(sys.argv[2])

    assert max_slice, "error: max_slice"
    # assert slice_id, 'error: slice_id'

    while True:
        run(_slice_id=slice_id, _max_slice=max_slice)
        time.sleep(60)
