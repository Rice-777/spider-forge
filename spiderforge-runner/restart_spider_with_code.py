# -*- coding: utf-8 -*-
"""
-------------------------------------------------
File:          restart_spider_with_code
IDE:           PyCharm
Description:   构建并重启 runner 容器（一个容器内同时跑 list / detail）
Author:        Rice
date:          2023/10/23 17:23
-------------------------------------------------
"""
import os

import paramiko
from pprint import pprint

# 通过环境变量注入部署目标，不要把真实服务器和密码写进仓库：
#   SF_DEPLOY_HOSTS=host1,host2  SF_DEPLOY_PROJECT_DIR=/path/to/spiderforge
#   SF_DEPLOY_COMPOSE_FILE=./spiderforge-runner/docker-compose.yml
#   SF_DEPLOY_PORT=22  SF_DEPLOY_USER=your-ssh-user  SF_DEPLOY_PASSWORD=your-ssh-password
PROJECT_DIR = os.environ.get('SF_DEPLOY_PROJECT_DIR', '/path/to/spiderforge')
COMPOSE_FILE = os.environ.get('SF_DEPLOY_COMPOSE_FILE', './spiderforge-runner/docker-compose.yml')

SSH_PORT = int(os.environ.get('SF_DEPLOY_PORT', '22'))
SSH_USER = os.environ.get('SF_DEPLOY_USER', 'your-ssh-user')
SSH_PASSWORD = os.environ.get('SF_DEPLOY_PASSWORD', '')


def _exec(ssh, cmd):
    _, stdout, stderr = ssh.exec_command(cmd)
    pprint(str(stdout.read()))
    pprint(str(stderr.read()))


def run():
    for item in slice_dispensing_list:
        host = item['server_ip']
        ssh = paramiko.SSHClient()
        ssh.set_missing_host_key_policy(paramiko.AutoAddPolicy())
        ssh.connect(host, port=SSH_PORT, username=SSH_USER, password=SSH_PASSWORD, timeout=15)

        print(f'---------开始处理 {host} ---------')
        print('构建并重启容器')
        _exec(
            ssh,
            f'cd {PROJECT_DIR} && LIST_SLICE="{item["list"]}" DETAIL_SLICE="{item["detail"]}" '
            f'docker compose -f {COMPOSE_FILE} up -d --build --force-recreate && docker image prune -f',
        )
        ssh.close()


if __name__ == '__main__':
    hosts = [h.strip() for h in os.environ.get('SF_DEPLOY_HOSTS', 'your-server').split(',') if h.strip()]
    slice_dispensing_list = [
        {
            'server_ip': h,
            'list': os.environ.get('LIST_SLICE', '10|0,9'),
            'detail': os.environ.get('DETAIL_SLICE', '5|0,4'),
        }
        for h in hosts
    ]

    run()
