# spiderforge-runner · 批量运行器

SpiderForge 的定时批量执行端：一个守护进程按切片（slice）拉起列表 / 详情任务进程，把 `enabled=true` 的采集配置持续跑起来。

- 位于 [spider-forge](https://github.com/Rice-777/spider-forge) 仓库的 `spiderforge-runner/` 目录，与 `spiderforge/`（服务本体）同级；
- 复用 `spiderforge/` 的代码（`utils.py` 把 `../spiderforge` 加入 `sys.path`），两者同仓库同版本；
- 容器名 `spiderforge-runner`，镜像由同仓库根目录的 build context 构建。

## 组成

| 文件 | 作用 |
|---|---|
| `check_task_online.py` | 守护进程入口：每 77 秒检查一次各切片进程是否存活，不在就 `nohup` 拉起；连续失败超过阈值会告警（企业微信，可选） |
| `run_list_online.py` | 列表切片任务：按 slice 取到期配置，拼接 `code_list` + `compose_list` + 运行期 hook 后执行，跑完更新 `next_run_at` |
| `run_detail_online.py` | 详情切片任务：取待处理数据，拼接 `code_detail` + `compose_detail`（注入 `detail_url`）后执行并回写状态 |
| `slice_dispensing.py` | 多机切片分配：按服务器数 × 每台并发算出各服务器的 list / detail 切片字符串 |
| `restart_spider_with_code.py` | 远程重建 runner 容器（SSH；主机 / 路径 / 凭据走 `SF_DEPLOY_*` 环境变量） |
| `utils.py` | 任务查询、代码拼接、子进程执行等工具（import spiderforge 的 config / store / proc / exec） |

## 快速开始

从 **spiderforge 仓库根目录** 执行（compose 的 build context 是仓库根，这样才能带上 `spiderforge/` 共用代码）：

```bash
cp spiderforge-runner/.env.example spiderforge-runner/.env   # 必填 PLATFORM_ES_KEY，并按需改 PLATFORM_ES_URL
docker compose -f spiderforge-runner/docker-compose.yml up -d --build
docker ps --filter name=spiderforge-runner
```

> 用的基础镜像和 spiderforge 服务本体是同一个（`spider_forge:v1.0`）；若拉取失败，按 [spiderforge README](../README.md)「4.3 部署」里「拉不到基础镜像？」的说明自建同名镜像即可。

本地直接跑（需先装好 `spiderforge/requirements.txt` 依赖并配好 `.env`，在 `spiderforge-runner/` 目录下）：

```bash
python check_task_online.py 10|0,9 5|0,4
# 参数：LIST_SLICE  DETAIL_SLICE（格式：总切片数|起始,结束）
```

## 环境变量

复制 `.env.example` 为 `.env` 填写（`spiderforge-runner/.env`）：

| 变量 | 说明 |
|---|---|
| `PLATFORM_ES_URL` | ES 地址（和 spiderforge 同集群；容器里默认 `https://host.docker.internal:9200`） |
| `PLATFORM_ES_KEY` | **必填**，ES 的 ApiKey（和 spiderforge 的 `PLATFORM_ES_KEY` 相同） |
| `SF_SPIDER_API_URL` | 反爬辅助服务地址（默认 `http://127.0.0.1:7777`） |
| `SF_PWR_API_URL` | 渲染服务地址（默认 `http://127.0.0.1:3333`） |
| `SF_QYWX_CORPID` / `SF_QYWX_CORPSECRET` / `SF_QYWX_AGENTID` | 企业微信通知（不配置则只写日志） |
| `LIST_SLICE` / `DETAIL_SLICE` | 传给 `check_task_online.py` 的两个切片参数（compose 里默认 `10|0,9`、`5|0,4`） |

多机扩容：用 `slice_dispensing.py` 生成每台机器的切片配置（`SF_SERVER_IPS` 逗号分隔），填进各台的 `.env` 或重启脚本即可。

## 日志与排障

- 守护进程日志：`docker logs spiderforge-runner`
- 切片进程日志在容器内 `/Spider/spiderforge-runner/list_{slice}_{时间戳}.log` / `detail_{slice}_{时间戳}.log`：

```bash
docker exec spiderforge-runner sh -c 'ls -lt /Spider/spiderforge-runner/*.log | head'
docker exec spiderforge-runner sh -c 'tail -n 60 /Spider/spiderforge-runner/<日志名>'
```

- 远处重建容器：`restart_spider_with_code.py`（先设 `SF_DEPLOY_HOSTS` / `SF_DEPLOY_USER` / `SF_DEPLOY_PASSWORD` 等环境变量）。

## License

MIT，见仓库根 `LICENSE`。
