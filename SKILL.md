---
name: spiderforge-project-guide
description: SpiderForge 项目速览（Agent 版）：快速了解项目本质与核心、如何创建采集配置并测试验证、批量运行（runner）的调度逻辑与排障要点。在接手 SpiderForge、创建/修改采集任务、排查采集或批量运行问题时使用。
---

# SpiderForge 项目速览（Agent 版）

> 给接手本项目的 Agent 用。目标：10 分钟内看懂项目本质，知道怎么建任务、怎么验证、批量运行怎么工作。
> 面向使用者的完整介绍见仓库根目录 `README.md`；技术细节见 `DETAIL.md`（前端「项目文档」可切换使用说明 / 技术细节）；接口字段以运行中的 `/docs` 和源码为准。

## 0. 一句话本质

**配置驱动的通用数据采集平台。** 把「一个网站怎么采」固化为一套配置（脚本 + 注入规则 + 元信息）存进 ES；运行配置时起独立子进程执行生成的 Python 脚本，按页把结果写进「一个 URL 一条文档」的 ES 文档；前端工作台负责查看和筛选；启用后的配置由独立的 runner 容器批量调度。

它不是爬虫框架，而是「**配置管理 + 执行 + 入库 + 监控**」的平台。写采集脚本的复杂度被模板和可视化点选吃掉了，Agent 的主要工作是**产出正确的配置、验证它、把它交给批量运行**。

## 1. 必须记住的六个核心事实

1. **配置是核心对象（`sf_codes`）**：`_id = sha256(name)`，名称唯一（中文/字母/数字/下划线/短横线/点，1~64 字符，不能有空格，不可改）；同名保存就是更新同一份。列表与详情各存一份：`code_list` / `code_detail`（原始脚本）、`compose_list` / `compose_detail`（运行注入规则）、`config_list` / `config_detail`（生成时的配置快照）；另有 `note`、`tags`、`enabled`、`interval`（采集间隔秒，默认 3600，60~2592000）、`next_run_at`（13 位 ms，列表任务到期时间，0=立即）、`last_run_at`。
2. **一条 URL 一行文档（`sf_data_raw`）**：`_id = sha256(https 化 url)`。列表写 `payload_list`，详情写 `payload_detail`，两者在同一条文档里互不覆盖；详情入库会置 `is_detail_handled=true` 并写 `detail_status`、`detail_at`、`updated_at`。
3. **去重是默认行为**：列表 `bulk create`，撞 `_id`（409）直接跳过，只计入 `conflict`；详情 `overwrite=False` 时已处理就跳过。想刷新已有内容必须显式 `overwrite=True`。
4. **字段约定**：列表字段 `title` / `url` / `date`（`url` 缺失或不合法则整条不入库）；详情字段 `content`（只有配置了 `content` 且解析出有效值才算 `detail_status='ok.'`，否则写入失败哨兵，如 `RequestSendError`、`StatusCodeError: 404`、`ParserError: <expr>`、`ContentError: not configured` / `no valid data`、`DomainError`、`RenderError`）。
5. **脚本契约**：代码里必须包含字面量 `CONFIG`（保存时后端会从代码反推 `config_*`，找不到直接 400）；生成的脚本含两行锚点 `'*******import*******'` 和 `'*******save*******'`，注入靠它定位，**不要删**。
6. **批量运行的两个硬前提**：配置 `enabled=true`，并且 `compose_list` / `compose_detail` 里存好了注入规则（列表选「入库」，详情选「实时详情+入库」）。runner 调度时只追加 `delay=1.7` / `page.end=777` 等运行期 hook，**不会**替你兜底注入保存逻辑。

## 2. 系统组成与关键文件

| 层 | 位置 | 作用 |
|---|---|---|
| 服务入口 / 鉴权 | `spiderforge/run.py`、`auth_gate.py` | FastAPI 组装、页面与 API、登录会话、限速 |
| 配置管理 | `spiderforge/codes/`、`store/store_class.py` | 配置 CRUD、导入导出、列表/趋势/数据查询 |
| 配置 → 代码 | `spiderforge/forge/forge_utils.py` | 把配置 JSON 渲染成可运行的采集脚本 |
| 注入 | `spiderforge/exec/exec_compose_cst.py`、`compose_ops.py` | 用 CST 改写脚本（注入 `save_rows` / `save_detail` / 替换 `{detail_url}`） |
| 采集内核 | `spiderforge/forge_core/` | fetchers（requests/curl_cffi/httpx/pwr_render）、XPath/JSON 解析、翻页 |
| 子进程执行 | `spiderforge/proc.py`、`runner_child.py`、`forge_kit.py` | 代码走 stdin 不落盘；`forge_kit` 可离线调 generate/compose/run |
| 入库与校验 | `spiderforge/platform_api.py`、`validators.py` | `save_rows` / `save_detail` / `mark_detail_status`，入库前清洗与默认值填充 |
| 数据 / 页面 API | `spiderforge/data/data_api.py`、`static/` | 数据查询、趋势、详情状态、工作台前端 |
| 批量运行 | `spiderforge-runner/` | 守护进程、list/detail 切片任务、切片分配、远程重启脚本 |
| 文档 | `README.md` / `DETAIL.md` / `SKILL.md` | 使用说明 / 技术细节 / 本速览 |
| 工具代码 | `spiderforge/cs_utils/` | `date_tools`（时间解析）/ `detail_tools`（`parse_detail`）是项目依赖；`auth_tools`（授权库取用/失效）、`spider_tools`（远程 spider_api / browser_pwr_api 封装，含地址池 `pick_base_url`）可选 |

**运行环境**

- 容器：`spiderforge`（5555，服务本体）、`spiderforge-runner`（批量运行）；若同时使用配套项目，还有 `spider_api`（7777）与 `browser_pwr_api`（3333，可选）；ES 在宿主机 9200（容器通过 `host.docker.internal` 连）。
- 服务本体：在 `spiderforge/` 目录 `docker compose up -d --build`（不动 `.env` 与 `jobs/`；构建后可自行 `docker image prune -f` 清理悬空镜像）。
- runner：在仓库根目录 `docker compose -f spiderforge-runner/docker-compose.yml up -d --build`。
- 远程重建 runner：`spiderforge-runner/restart_spider_with_code.py` 通过 `SF_DEPLOY_*` 环境变量指定目标主机与 SSH 凭据（见脚本开头注释）。
- 日常维护：可用自己的 cron / 定时任务对两个容器执行 `docker compose up -d --build --force-recreate` 并清理镜像。

## 3. 鉴权与 API 速查

Agent 调接口统一用请求头 **`X-Auth-Key: <SF_AUTH_KEY>`**，不需要走登录页 / cookie。密钥在 `spiderforge/.env` 的 `SF_AUTH_KEY`。

```bash
export SF_BASE=http://127.0.0.1:5555             # 或你的公网域名
export SF_KEY=<SF_AUTH_KEY>
export H="X-Auth-Key: $SF_KEY"
```

| 方法 | 路径 | 用途 |
|---|---|---|
| GET | `/api/meta` | 健康检查 + 运行时元信息（顺带验 ES） |
| POST | `/api/generate` | 配置 JSON → `{code, warnings, filename}`（不落库） |
| GET | `/api/compose/ops?kind=list\|detail` | 取可选注入规则（`入库` / `实时详情` / `实时详情+入库`），其 `config` 原样存进 `compose_*` |
| POST | `/api/codes` | 保存配置（JSON，或纯代码 body + query `name`/`kind`）；同名即更新 |
| GET | `/api/codes?q=&tag=&date=&date_field=&limit=&offset=` | 配置列表（含 `enabled`、`interval`、`next_run_at`、`list_count`、`detail_count`、`last_run_at`） |
| GET | `/api/codes/exists?name=` | 按名称查重 |
| GET / PUT | `/api/codes/{id}` | 取配置 / 局部更新（改 `enabled`、`compose_*`、`code_*`） |
| DELETE | `/api/codes/{id}` | 删除配置并连带删掉它的数据（危险） |
| DELETE | `/api/codes/{id}/data` | 只删该配置名下的数据，保留配置 |
| POST | `/api/codes/{id}/run` | 执行配置代码，SSE 返回事件流（`start/log/item/error/done`） |
| POST | `/api/run/test` | 快速跑一段代码（不落库、无配置身份），只适合纯解析验证 |
| GET | `/api/data?code_id=&handled=0\|1&detail_status=&abnormal=1&keyword=&limit=&offset=` | 查采集数据，返回 `{items,total,stats}` |
| GET | `/api/data/{data_id}/doc` | 看这条数据的 ES 原始文档（`payload_list` / `payload_detail`） |
| POST | `/api/data/{data_id}/detail-status` | 重置/修改详情状态，如 `{"is_detail_handled": false}` |
| GET | `/api/trends?days=30` | 每日趋势统计 |
| GET / POST | `/api/codes/export` / `/api/codes/import?dry_run=1` | 配置 CSV 导出 / 导入（必须是导出格式） |

## 4. 怎样创建任务（配置）

### 4.1 推荐路径（API，可脚本化）

**第 1 步：生成脚本**

```bash
curl -sS -H "$H" -H 'Content-Type: application/json' -X POST "$SF_BASE/api/generate" -d '{
  "kind": "list",
  "url": "https://example.com/news/list.html",
  "parse": {
    "mode": "lxml",
    "item_xpath": "//ul[@class=\"news-list\"]/li",
    "fields": [
      {"name": "title", "expr": "./a/text()"},
      {"name": "url", "expr": "./a/@href"},
      {"name": "date", "expr": "./span/text()"}
    ]
  },
  "page": {"enabled": true, "mode": "params", "key": "page", "start": 1, "end": 5}
}'
```

关键点：

- `parse.mode`：`lxml`（XPath）/ `json`（接口，配 `json_root`）/ `none`（只抓正文）。
- 列表 `item_xpath` 锚定「每条数据」容器，`fields[].expr` 相对容器写；取属性用 `/@href`、`/@title` 最稳（`kind` 可为 `text` / `attr` / `html` / `many`）。
- 详情用 `kind: "detail"`，字段里必须有 `{"name": "content", ...}`；需要保留 HTML 正文时用 `"kind": "html"`。
- `page.end` 默认 5（批量运行期会被 hook 覆盖为 777）；`delay` 默认 0.1，批量运行期被覆盖为 1.7。
- 返回 `{code, warnings, filename}`；`warnings` 要读，可能提示空字段或规则问题。

**第 2 步：取注入规则**

```bash
curl -sS -H "$H" "$SF_BASE/api/compose/ops?kind=list"   # 选 label=入库 的 config
curl -sS -H "$H" "$SF_BASE/api/compose/ops?kind=detail" # 选 label=实时详情+入库 的 config
```

- 列表必须用「入库」：它注入 `from platform_api import save_rows, paging_stop` 以及保存点代码。
- 详情必须用「实时详情+入库」：它会用 `{detail_url}` 替换 `CONFIG['url']`，并注入 `save_detail(...)`；只选「实时详情」不会写库，选「无」则地址和保存都没有。
- 拿到的整个 `config` 对象（`{"hooks": [...]}`）原样存进配置的 `compose_list` / `compose_detail`。

**第 3 步：保存配置**

```bash
curl -sS -H "$H" -H 'Content-Type: application/json' -X POST "$SF_BASE/api/codes" -d '{
  "name": "示例站-通知公告",
  "note": "列表+详情，验证用",
  "tags": ["示例"],
  "enabled": false,
  "code_list": "<第 1 步返回的 code>",
  "compose_list": { "...": "从 ops 取到的「入库」config" }
}'
```

返回值 `{id, created, item}`。`id` 就是后面运行/查询要用的配置 id。

- 同一份配置补详情：再次 `POST /api/codes`，只带 `name` + `code_detail` + `compose_detail`，会合并到同一行；或用 `PUT /api/codes/{id}`。
- 新建**默认 `enabled=false`**，这是故意的：验证通过后再 `PUT /api/codes/{id}` 把 `enabled` 改成 `true` 才会进批量。
- 纯代码 body 写法（适合从脚本文件导入）：
  ```bash
  curl -sS -H "$H" -X POST "$SF_BASE/api/codes?name=示例站-列表" \
       -H "Content-Type: text/plain" --data-binary @list.py
  # 详情把 ?kind=detail 带上，body 落到 code_detail
  ```
- 批量创建多个配置：循环调用 `POST /api/codes`（名称必须不同）；也可以组装成导出格式 CSV 走 `POST /api/codes/import?dry_run=1` 先预览再正式导入（同名覆盖）。

**第 4 步：不经过服务的离线方式（可选）**

本地 venv 里可 `import forge_kit`（`spiderforge/` 加入 `sys.path`）：

```python
import forge_kit as kit
code = kit.generate({"url": "https://example.com/list", "parse": {
    "mode": "lxml", "item_xpath": "//li",
    "fields": [{"name": "title", "expr": "./a/text()"},
               {"name": "url", "expr": "./a/@href"}]}})
print(code["warnings"])
injected = kit.compose(code["code"], op="入库", kind="list")["code"]
```

限制：`forge_kit` 不落库，只适合生成/拼装检查；真正入库仍需通过 HTTP API 或连接 ES 的环境。

### 4.2 详情配置的额外注意点

- 详情脚本本身只抓 `CONFIG['url']` 这一个地址；单条/批量运行时由注入规则把 `{detail_url}` 换成数据行的链接（所以 `compose_detail` 必须包含地址替换）。
- 详情默认**不允许跨主域**：详情链接的主域必须与列表页主域（注册域）一致，否则直接返回 `DomainError: ...` 并且不发请求。确实需要跨域时，在生成详情配置里设 `"accept_different_domain": true`。
- 详情 `fields` 里的正文必须命名为 `content`，否则 `detail_status` 会是 `ContentError: not configured`。

## 5. 测试与验证（Agent 必须走完的四段）

**原则**：用独立的测试配置（建议名称带 `测试-`、标签含 `测试`、`page.end` 设 1~2、`enabled=false`），先试跑不入库，再验证入库，最后清理。**不要拿生产启用配置练手**——测试入库会把真实数据标成已处理，影响批量。

### 5.0 预检

- `GET /api/meta` 返回 200 且 ES ok（连不上先修 ES，不要盲目重试）。
- 检查生成代码：含 `CONFIG = {...}`、两行锚点 `'*******import*******'` / `'*******save*******'`、`url` 字段规则存在。
- 确认 `compose_list` / `compose_detail` 非空且来自 `/api/compose/ops`。

### 5.1 列表试跑（不写库）

保存配置后（即使存了 `compose_list`），不带 `apply_store_compose` 运行只会执行原始代码、**不会入库**：

```bash
curl -N -sS -H "$H" -H 'Content-Type: application/json' \
  -X POST "$SF_BASE/api/codes/<code_id>/run" \
  -d '{"type":"list","code":"","timeout":120}'
```

SSE 事件为 `event: start` → `log`（逐行）→ `item` → `done`（或 `error`）。看日志：

- 每页摘要：`*********************** page: 1 cost: 0.3s data_count: 25 api: ... ***********************`
- 数据行：`1. 标题 | 链接 | 日期`
- 结束：`all done ✔`，`event: done` 的 `status` 为 `done`。

`data_count: 0` 或没有数据行 → 检查 `item_xpath` / `fields` 的 XPath（字段的「真实值」在页面上也能预览）；请求报错看 `log` 中的哨兵。

### 5.2 列表入库验证

带 `apply_store_compose: true` 运行，服务端会先注入库里存的 `compose_list` 再跑：

```bash
curl -N -sS -H "$H" -H 'Content-Type: application/json' \
  -X POST "$SF_BASE/api/codes/<code_id>/run" \
  -d '{"type":"list","code":"","apply_store_compose":true,"timeout":180}'
```

日志应出现：`saved N (created A updated B conflict C)   cost: ...s`。

然后验证数据：

```bash
curl -sS -H "$H" "$SF_BASE/api/data?code_id=<code_id>&limit=5&offset=0"
```

- 返回 `{items, total, stats}`；确认 `total > 0`，`items[].title` / `url` 非空，`has_list=1`。
- 可再看原始文档：`GET /api/data/<item.id>/doc`，确认 `payload_list.fields`、`payload_list.date_ts` 正确。
- 幂等性：立刻用同样参数再跑一次，应变成 `created 0`、`conflict N`，`total` 不变，这是正常的。

> `/api/run/test` 不带配置身份（`code_id=0`），`save_rows` 无法入库；它只适合验证纯抓取解析，不要用它测入库。

### 5.3 详情验证

从列表数据里挑一条未处理的行：

```bash
curl -sS -H "$H" "$SF_BASE/api/data?code_id=<code_id>&handled=0&limit=1"
# 取 items[0].id 和 items[0].url
```

用 `apply_store_compose: true` 跑详情，并把这一行的 URL 作为 `params.detail_url` 传进去（供 `{detail_url}` 占位符替换）：

```bash
curl -N -sS -H "$H" -H 'Content-Type: application/json' \
  -X POST "$SF_BASE/api/codes/<code_id>/run" \
  -d '{"type":"detail","code":"","data_id":"<row_id>","apply_store_compose":true,"params":{"detail_url":"<row_url>"},"timeout":180}'
```

日志应出现 `cost: ... detail_status: ok.` 和 `详情已入库: <url>  cost: ... detail_status=ok.`。

再查这条数据确认状态：`GET /api/data?code_id=<code_id>&detail_status=ok.`（或按 `keyword` 查），`is_detail_handled=true`、`detail_status="ok."`；看 `/api/data/<row_id>/doc` 的 `payload_detail.fields.content` 有内容。

异常状态码速查：

| detail_status | 含义 / 处理 |
|---|---|
| `ok.` | 正常，正文有效 |
| `RequestSendError` / `ProxyError` / `StatusCodeError: 404` 等 | 请求层失败：网络/超时/HTTP 状态 |
| `ParserError: <expr>` | `content` 字段的 expr 没命中（值为 None） |
| `ContentError: not configured` | 没配名为 `content` 的字段 |
| `ContentError: no valid data` | 命中了但值为空串/纯空白/`[]` |
| `DomainError: ...` | 详情与列表主域不一致被拦截；确认合法则设 `accept_different_domain: true` |
| `RenderError: ...` | 浏览器渲染服务不可达/超时/页面失败 |

重置某条状态以便重测：`POST /api/data/<row_id>/detail-status`，body `{"is_detail_handled": false}`。
清理测试数据：`DELETE /api/codes/<id>/data`（只删数据）或 `DELETE /api/codes/<id>`（配置+数据一起删）。

### 5.4 验证通过后

`PUT /api/codes/<id>`，body `{"enabled": true}`。**不需要重启任何容器**：启用会把 `next_run_at` 置 0，列表切片每 60 秒轮询一次并只取到期配置（`enabled=true` 且 `next_run_at <= now`）；详情任务每 37 秒一轮且不受 `next_run_at` 限制。`interval` 默认 3600 秒，60~2592000，可在 `PUT /api/codes/<id>` 或「查看配置」里改。

## 6. 批量运行逻辑（runner）

### 6.1 组成与启动

- 一个容器 `spiderforge-runner` 跑一台服务器上的全部切片进程，入口：
  `python ./spiderforge-runner/check_task_online.py <LIST_SLICE> <DETAIL_SLICE>`
  例如 `10|0,9 5|0,4` = 列表 10 个切片（id 0~9，10 个进程）+ 详情 5 个切片（id 0~4，5 个进程），共 15 个采集进程。
- 切片数量由 `slice_dispensing.py` 按「服务器数 × 每台并发」算；把输出的 dict 列表填进 `restart_spider_with_code.py` 的 `slice_dispensing_list`，运行它即可远程重建 runner（`docker compose ... up -d --build --force-recreate`，构建后 `docker image prune -f`）。
- 新增/停用配置 **不需要**改切片或重启容器，切片查询每次循环实时读 ES。

### 6.2 守护进程 `check_task_online.py`

- 启动时按入参算出所有任务（每个 `run_list_online` / `run_detail_online` 切片一个），用 `nohup` 拉起，日志落在容器内 `/Spider/spiderforge-runner/list_{slice_id}_{时间戳}.log` / `detail_{slice_id}_{时间戳}.log`，stdout/stderr 都进该文件。
- 每 **77 秒** 扫一次 `ps -ef`，发现某个切片进程不在就重新拉起并计数 `+1`；同一任务累计重启超过 `WARNING_NUM=7` 时，连续发 3 条企业微信告警并把计数置 `-1`。
- 每个子任务单次执行超时 `timeout=7777s`（`utils.time_out`）；脚本卡死时最长可占住切片约 2 小时才被杀，这是慢任务的兜底边界。
- 容器 `docker logs` 里的 `execute: nohup ...` 行就是每次拉起/重拉的记录；如果某个切片反复出现 execute，说明它一直挂，去看最新日志排错。

### 6.3 列表切片 `run_list_online.py`

1. 用 ES `slice(id, max)` 查询 `sf_codes` 中 `enabled=true` **且 `next_run_at <= 当前 13 位 ms`** 的配置（到期才跑；没有缺失兜底）。
2. 对每个配置：`get_code` → 用库里存的 `compose_list`（入库规则）注入原始 `code_list` → 再叠加运行期 hook：`CONFIG["delay"]=1.7`、`CONFIG["page"]["end"]=777`。
3. 以 `PLATFORM_CODE_ID=配置id` 起子进程执行注入后的脚本（日志流到切片日志文件）。
4. 跑完（无论成功/空页/失败）把 `next_run_at` 推进为 `now_ms + interval*1000`（成功有数据时 `platform_api._mark_last_run` 在第一页保存时已写一次 `last_run_at` + `next_run_at`，runner 结束后兜底重写 `next_run_at`）。
5. 一轮跑完后 `sleep 60s` 再开始下一轮（列表最小间隔就是 60 秒）。

**增量机制来自 `save_rows`（存在 `compose_list` 里）**：每页 `bulk create` 写入，URL 相同撞 409 自动跳过；`repeat=1` 表示连续 1 页没有任何新增就 `paging_stop()` 停止翻页。所以批量运行本质是「每 60 秒轮询到期配置（实际频率由 `interval` / `next_run_at` 控制），直到遇到一整页旧数据就收工」，重复运行不会重复入库。

### 6.4 详情切片 `run_detail_online.py`

1. 同样用 ES `slice(id, max)` 查 `sf_codes` 的 `enabled=true` 配置 → 打乱 → 每 50 个配置 id 分一组，作为该切片的任务组（所以某一个 detail 切片可能分到多个配置，也可能空转）。
2. 每轮对本切片的每个配置组：
   - 查 `sf_data_raw` 中 `code_id ∈ 组` 且 `is_detail_handled=false` 的待处理数据；
   - **每个 `code_id` 只取最新 10 条**（按 `payload_list.date_ts` 降序，`top_hits size=10`），合并打乱；
   - 逐条处理：取配置的 `code_detail` → 用库里存的 `compose_detail` 注入，并把 `detail_url` 参数替换成该行 `payload_list.fields.url`（这就是真实详情地址进入 `CONFIG['url']` 的方式）→ 再叠加运行期 hook（`delay=1.7`、去掉 `pprint` 行）；
   - 以 `PLATFORM_DATA_ID=该行_id` 起子进程执行，写 `payload_detail` 与 `is_detail_handled=true`、`detail_status`、`detail_at`。
3. 一轮处理完 `sleep 37s` 再下一轮。

**由此推出的重要结论**：

- `compose_detail` 必须存「实时详情+入库」，否则批量详情要么抓不到正确 URL，要么不写库。
- 详情并行度按**配置**分片，不按数据分片：配置少时可能只有 1 个详情切片在干活，其余空转；单配置数据多时会按每轮最多 10 条慢慢排队消化。
- 处理过的行（无论 `ok.` 还是失败状态）都算 `is_detail_handled=true`，批量不会自动重跑；要重跑用 `POST /api/data/{id}/detail-status {"is_detail_handled": false}` 重置。

### 6.5 观察与排障

**看进展**

- 前端工作台：采集趋势（4 张图），配置信息的「上一次成功运行」「下一次运行」「数据条数（详情/列表）」，采集数据按「详情状态 / 异常 / 日期」筛。
- API：`GET /api/codes?q=<名称>`、`GET /api/data?code_id=<id>&handled=0&limit=1`（看 `stats.unhandled`）、`GET /api/trends`。
- 容器（在部署主机上）：
  ```bash
  docker ps --filter name=spiderforge-runner
  docker logs --tail 100 spiderforge-runner
  docker exec spiderforge-runner sh -c 'ls -lt /Spider/spiderforge-runner/*.log | head'
  docker exec spiderforge-runner sh -c 'tail -n 60 /Spider/spiderforge-runner/<日志名>'
  docker exec spiderforge-runner sh -c 'ps -ef | grep run_'
  ```
  注意日志在容器内的 `/Spider/spiderforge-runner/`，不是宿主机目录。

**常见现象对照**

| 现象 | 先查什么 |
|---|---|
| 配置已启用但列表没数据 | `compose_list` 是否存了「入库」；最新 list 日志是否有 `saved`；是否全是 `conflict`（数据早已入库） |
| 列表有数据但详情不动 | `compose_detail` 是否为「实时详情+入库」；`enabled`；该配置落在哪个 detail 切片、对应进程是否在跑 |
| 详情大量异常 | 用 `detail_status` 码对照 §5.3；跨域设 `accept_different_domain`；字段名必须是 `content` |
| 切片进程反复重启 | `docker logs spiderforge-runner` 的 `execute:` 次数与时间；看最新日志末尾 traceback / 超时 |
| 接口 401 | `X-Auth-Key` 错误或不是 `spiderforge/.env` 里的 `SF_AUTH_KEY` |
| 接口 429 | `/api/run*` 同时运行并发达上限 `MAX_CONCURRENCY=3`，等前一个结束 |
| 页面 ES 异常提示 / 503 | `GET /api/meta` 确认 ES；先修 ES 再操作 |

**修改与回滚**

- 改启用：`PUT /api/codes/{id} {"enabled": true|false}`（立即生效于下一轮调度）。
- 只清某配置的数据重采：`DELETE /api/codes/{id}/data`；记录已处理的可单条重置状态。
- 删配置连同数据：`DELETE /api/codes/{id}`（不可恢复，生产慎用）。
- 生产发布：服务本体在 `spiderforge/` 目录 `docker compose up -d --build`；runner 代码变动后在仓库根目录重新构建 `spiderforge-runner` 容器（远程重建参考 `spiderforge-runner/restart_spider_with_code.py`，目标主机用 `SF_DEPLOY_*` 环境变量配置）。

## 7. Agent 操作清单（照着做）

- [ ] 先看状态：`GET /api/meta`、`GET /api/codes?q=...`（查重）、`GET /api/compose/ops`。
- [ ] 新建配置用独立名称（建议带 `测试-` 前缀或明确业务名），`enabled` 保持 `false`，写清 `tags` 便于后续归类。
- [ ] 每个配置保存后检查：`code_*` 有 `CONFIG` 和两行锚点；`compose_list` =「入库」、`compose_detail` =「实时详情+入库」。
- [ ] 验证三段走完再启用：不带注入试跑 → 带注入验证列表入库 → 挑一行验证详情 `ok.`。
- [ ] 测试数据用完清理（`DELETE .../data`）或重置详情状态，别污染正式数据。
- [ ] 启用用 `PUT /api/codes/{id}`，不需要重启容器；靠日志和 `/api/data` 的 `stats` 确认批量进展。
- [ ] 不要直接改 ES 索引、不要删生成代码里的锚点、不要改配置名称（改名=新建）、不要用 `/api/run/test` 测入库。

## 8. 最小端到端示例（Python，便于 Agent 改写）

```python
import os, requests

BASE = os.environ.get("SF_BASE", "http://127.0.0.1:5555")
H = {"X-Auth-Key": os.environ["SF_KEY"]}

# 1) 取「入库」注入规则
ops = requests.get(f"{BASE}/api/compose/ops", params={"kind": "list"}, headers=H).json()["ops"]
save_op = next(o for o in ops if o["label"] == "入库")["config"]

# 2) 生成列表代码
gen = requests.post(f"{BASE}/api/generate", headers=H, json={
    "kind": "list",
    "url": "https://example.com/news/list.html",
    "parse": {"mode": "lxml", "item_xpath": "//ul/li", "fields": [
        {"name": "title", "expr": "./a/text()"},
        {"name": "url", "expr": "./a/@href"},
        {"name": "date", "expr": "./span/text()"}]},
    "page": {"enabled": True, "mode": "params", "key": "page", "end": 1},
}).json()
print("warnings:", gen.get("warnings"))

# 3) 保存配置（默认停用）
saved = requests.post(f"{BASE}/api/codes", headers=H, json={
    "name": "测试-示例站", "tags": ["测试"], "enabled": False,
    "code_list": gen["code"], "compose_list": save_op,
}).json()
cid = saved["id"]

def run(payload):
    with requests.post(f"{BASE}/api/codes/{cid}/run", headers=H, json=payload, stream=True) as r:
        r.raise_for_status()
        for line in r.iter_lines(decode_unicode=True):
            if line and (line.startswith("event:") or line.startswith("data:")):
                print(line)

# 4) 先试跑（不注入、不入库），确认日志有数据
run({"type": "list", "code": "", "timeout": 120})
# 5) 再带注入入库，确认日志出现 saved ...
run({"type": "list", "code": "", "apply_store_compose": True, "timeout": 180})
# 6) 查数据
data = requests.get(f"{BASE}/api/data", params={"code_id": cid, "limit": 5}, headers=H).json()
print(data["total"], data["stats"])
```

验证通过后再写详情、再 `PUT` 启用；需要清理时 `DELETE {BASE}/api/codes/{cid}/data` 或 `DELETE {BASE}/api/codes/{cid}`。
