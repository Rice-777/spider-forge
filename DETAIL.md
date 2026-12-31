# SpiderForge · 采集工坊

把「可视化配置生成代码」和「代码管理 + 执行 + 入库」合成一个最小闭环：
**配置 → 生成 → 保存 → 运行 → 入库 → 查数据**。

- 服务：FastAPI + SSE。端口和监听地址都从 `config.py` 读（`PORT` 默认 **5555**、`HOST` 默认 **0.0.0.0**），
  分别可用 `SF_PORT` / `SF_HOST` 覆盖。**默认是全网可达**，安全前提见 §2.1
- 存储：Elasticsearch（`https://127.0.0.1:9200`，ApiKey 认证，索引 `sf_codes / sf_data_raw / sf_snippets / sf_auth`）
- 执行：每次运行起独立子进程，代码走 stdin 不落盘，stdout 流式回传
- 定位：只做三件事——**代码模板生成、SSE 执行代码、额外操作注入**。
  其他一切（字段清洗、域名校验、任务调度、权限）都不在这层。
- 不做边界兜底：使用者熟悉并严格遵守规范，代码形态、锚点、参数由使用者保证；
  平台只负责按配置改代码、把错误如实报出来。

> 目录：1 目录结构 · 2 快速开始 · 3 接口 · 4 前端约定 · 5 配置 · 6 原理 ·
> 7 部署 · 8 注意事项 · 9 排错

---

## 1. 目录结构

```
spider-forge/
├─ spiderforge/             # 服务本体（FastAPI + 采集内核 + 前端）
│  ├─ run.py                  # 唯一入口：FastAPI 装配 + 异常处理 + 中间件 + lifespan + uvicorn.run
│  ├─ config.py               # 唯一读环境变量的地方，导出常量 + child_env() + worker_python()
│  ├─ cs_logger.py            # 日志格式（只输出 stdout/stderr，不写文件）
│  ├─ jobs.py                 # 并发信号量 slots、JOBS 注册表、JobHandle
│  ├─ runner_child.py         # 子进程入口：stdin 读 spec → 灌 linecache → exec
│  ├─ platform_api.py         # 子进程内的写库能力（compose 注入的 save_rows / save_detail / paging_stop）
│  ├─ compose_ops.py          # 拼装的「额外操作」配置（注入什么代码、参数多少，改这里）
│  ├─ validators.py           # 入库前的字段校验与清洗（纯函数）
│  ├─ paging.py               # 列表接口的分页边界（limit/offset 校验，唯一一处）
│  ├─ proc.py                 # 子进程工具（起进程/读管道/杀进程树，不依赖 FastAPI）
│  ├─ forge_kit.py            # 单独调用入口：generate / compose / run（不启服务也能用）
│  ├─ auth_gate.py            # 前置鉴权：登录页 + 会话表（落盘 jobs/auth_sessions.json）+ 限速
│  │
│  ├─ store/                  # 存储层
│  │  ├─ store_class.py       #   CodeStore：codes 增删改查 + 采集数据（sf_data_raw）查询
│  │  └─ store_utils.py       #   ES 连接、索引定义、doc_id、时间戳
│  │
│  ├─ codes/                  # 功能包：代码库
│  │  ├─ codes_api.py         #   /api/codes 的 CRUD
│  │  └─ codes_class.py       #   CodeIn 入参模型
│  │
│  ├─ data/                   # 功能包：采集数据
│  │  └─ data_api.py          #   /api/data、/api/data/{id}、/{id}/doc、/{id}/detail-status、/api/trends
│  │
│  ├─ snippets/               # 功能包：代码片段库
│  │  └─ snippets_api.py      #   /api/snippets 的 CRUD + JSON 导入导出
│  │
│  ├─ auth_lib/               # 功能包：请求授权库（sf_auth）
│  │  └─ auth_lib_api.py      #   /api/auth-lib 的 CRUD + JSON 导入导出
│  │
│  ├─ forge/                  # 功能包：配置 → 代码
│  │  ├─ forge_api.py         #   /api/generate、/api/preview
│  │  ├─ forge_class.py       #   GenerateRequest / PreviewRequest
│  │  └─ forge_utils.py       #   渲染器（CONFIG + before_save + main）
│  │
│  ├─ exec/                   # 功能包：执行
│  │  ├─ exec_api.py          #   /api/compose/ops、/api/codes/{id}/compose、/{id}/run、/api/run/test
│  │  ├─ exec_class.py        #   ComposeIn / RunIn / RunTestIn
│  │  ├─ exec_compose_cst.py  #   代码拼装：compose(code, config)，改语法树
│  │  ├─ vendor/              #   外部单文件工具（与上游同源，见下方「vendor 同步」）
│  │  │  └─ cst_composer.py   #     通用 CST 改写器（依赖 libcst）
│  │  └─ exec_utils.py        #   起子进程、读管道、事件流、SSE 格式化、一次性执行
│  │
│  ├─ ops/                    # 功能包：页面 + 运维
│  │  ├─ ops_api.py           #   页面（/ /list /editor /detail /readme /snippets /auth-lib）+ /demo + /story/{id} + /api/meta + /api/config
│  │  └─ ops_demo.py          #   内置示例站（可翻页的列表页 + 详情页）
│  │
│  ├─ forge_core/             # 采集内核（生成的脚本 import 它，独立于服务）
│  │  ├─ config.py            #   默认值 / 默认请求头 / 失败哨兵
│  │  ├─ fetchers.py          #   requests / curl_cffi / httpx / pwr_render + 工厂
│  │  ├─ parsers.py           #   XPathParser（容器 + 相对 XPath）/ JsonParser
│  │  ├─ pager.py             #   page_configs：url / params / data / offset 翻页
│  │  └─ report.py            #   brief / brief_line：一行速览
│  │
│  ├─ static/                 # 前端（工作台 / 配置 / 编辑 / 详情 / 文档 / 片段库 / 授权库 + 示例站）
│  │  ├─ auth.js              #   共用：包一层 fetch，任何接口回 401 就跳登录页
│  │  ├─ login.html           #   登录页（自包含，不引用 /static，未登录也能渲染）
│  │  ├─ clearable.css + .js  #   共用：给所有输入框挂「清空 ×」（新增输入框自动生效）
│  │  ├─ esstatus.css + .js   #   共用：ES 连不上时的右下角提示条（默认只探一次，见 §4.3）
│  │  ├─ copycell.js          #   共用：表格单元格悬停复制（新列自动生效）
│  │  ├─ picker.js            #   共用：列表 / 详情页的 iframe 点选运行时（注入 srcdoc）
│  │  ├─ hscroll.js           #   共用：预览区底部横向滑条（iframe 被撑宽时可拖）
│  │  ├─ highlight.js         #   共用：HTML 源码高亮（源码视图 / 详情预览）
│  │  ├─ index.html           #   工作台：配置信息 / 采集数据 / 采集趋势（ECharts 折线图）
│  │  ├─ list.html + .js      #   可视化配置生成（点选 XPath + 翻页 + 保存）
│  │  ├─ editor.html + .js    #   编辑运行页：入库开关 + 运行/停止 + 数据预览
│  │  ├─ detail.html + .js    #   详情采集页
│  │  ├─ readme.html          #   项目文档页：渲染根目录 README.md（使用说明）/ DETAIL.md（?doc=detail 技术细节），改完自动刷新
│  │  ├─ snippets.html        #   代码片段库：增删改查 + 搜索/标签筛选 + JSON 导入导出（CodeMirror）
│  │  ├─ auth_lib.html        #   请求授权库：name/content/is_valid 增删改查 + JSON 导入导出（CodeMirror）
│  │  ├─ demo.html            #  内置示例站（可翻页列表 + 详情页，/demo 用）
│  │  ├─ demo.json            #  JSON 模式的示例响应（配「解析方式 = json」时对照用，不被 /demo 加载）
│  │  └─ vendor/              #   离线第三方前端资源
│  │     ├─ codemirror/       #     CodeMirror 5
│  │     └─ echarts/          #     ECharts 5.5.0（echarts.min.js，首页采集趋势图表）
│  │
│  ├─ cs_utils/               # 【工具代码】date_tools / detail_tools 是项目依赖；auth_tools / spider_tools 可选
│  │  ├─ date_tools.py        #   时间解析 / 转换（validators import）
│  │  ├─ detail_tools.py      #   parse_detail（新详情模板 import）
│  │  ├─ auth_tools.py        #   请求授权库 sf_auth 的读取（按名随机取有效）与失效标记，脚本里可选使用
│  │  └─ spider_tools.py      #   可选：spider_api（7777）/ browser_pwr_api（3333）的封装，默认不调用
├─ spiderforge-runner/      # 批量运行容器（每台服务器一个容器，同时跑 list / detail 切片）
│  ├─ docker-compose.yml    #   构建（dockerfile_inline）+ 启动 runner 容器
│  ├─ check_task_online.py  #   容器内守护：按切片拉起并重启 list / detail 进程
│  ├─ run_list_online.py    #   列表切片任务
│  ├─ run_detail_online.py  #   详情切片任务
│  ├─ slice_dispensing.py   #   生成包含 server_ip / list / detail 的切片配置
│  ├─ restart_spider_with_code.py  # 远程构建并重启 runner 容器（docker compose）
│  ├─ utils.py              #   子进程执行 / 代码注入 / 待处理任务查询
│  ├─ README.md             #   批量运行器说明
│  └─ .env.example          #   环境变量示例
├─ README.md                # 使用说明（仓库根；GitHub 首页与前端「项目文档」读它）
├─ DETAIL.md                # 技术细节（前端「项目文档」?doc=detail 读它）
├─ SKILL.md                 # Agent 版项目速览：本质、建任务与验证、批量运行逻辑
├─ .dockerignore            # 仓库根构建上下文过滤（两个镜像共用）
└─ LICENSE
```

### 1.1 两个「非项目代码」目录

| 目录 | 定位 | 进镜像? |
|---|---|---|
| `spiderforge/cs_utils/` | **工具代码**：`date_tools.py`（`validators` 的时间解析）与 `detail_tools.py`（新详情模板的 `parse_detail`）是项目依赖，别删；`auth_tools.py` / `spider_tools.py` 可选 | ✅ 随应用镜像 `COPY ./spiderforge/ /Spider` 进镜像 |

新建自己的小工具优先放 `spiderforge/cs_utils/`，而不是往项目根目录扔零散脚本。

依赖方向单向：

```
run → codes / data / exec / forge / ops 的 *_router
        ↓
      store → store_utils → config
        ↓
      jobs / cs_logger
```

`forge_core` 是**被生成的脚本**引用的库，不依赖服务端任何模块；`platform_api` 反过来只依赖
`store.store_utils`（拿 ES 连接和 `doc_id` 规则）。

---

## 2. 快速开始

```bash
# 1) 依赖：虚拟环境放在「项目同级目录」= spiderforge 的上一级，需要 Python 3.13+
#    在 spiderforge 目录里执行：
cd ..
.venv/Scripts/python.exe -m pip install -r spiderforge/requirements.txt

# 2) 服务（先确保 ES 起来了，见 5.4）
cd spiderforge
../.venv/Scripts/python.exe run.py
```

**venv 跟着项目走**：它的位置是 `spiderforge/../.venv`（即 `spider-forge/.venv`），不是某个固定的绝对路径。
把整个 `spider-forge` 目录一起搬，venv 就跟着走；只搬 `spiderforge` 一个子目录的话，需要在它上一级重新建一份 venv（重新装依赖，第一次慢一点）。

启动后：

下面用 `$PORT` 代表端口号，取值就是 `config.PORT`（默认 **5555**，可用 `SF_PORT` 覆盖）。
在 shell 里先取一次，示例就能直接粘：

```bash
PORT=5555          # = config.PORT 的值；改过 config.py 就跟着改这里
# 想从局域网访问，把地址里的 127.0.0.1 换成机器 IP（监听地址默认 0.0.0.0）
```

| 地址 | 用途 |
|---|---|
| `http://127.0.0.1:$PORT/` | 工作台（首页）：配置信息 / 采集数据 |
| `http://127.0.0.1:$PORT/list` | 列表采集：可视化配置生成（点选 XPath）。旧地址 `/config` 会 307 跳到这里 |
| `http://127.0.0.1:$PORT/editor?type=list&id=<配置 id>` / `?type=detail&id=<数据行 id>` | 编辑运行页：`id` 就是对应索引的 `_id`（列表=`sf_codes._id`，详情=`sf_data_raw._id`）；没有数据行的配置级详情页用 `?type=detail&code_id=<配置 id>`（额外操作固定为「无」且下拉禁用，只跑代码本身；要入库从数据行「运行」进入） |
| `http://127.0.0.1:$PORT/detail` | 详情采集页 |
| `http://127.0.0.1:$PORT/demo` | 内置示例站（可翻页，试配置用） |
| `http://127.0.0.1:$PORT/docs` | 接口文档（Swagger UI，首页右上角「接口文档」也进这里） |

### 2.1 登录（前置鉴权）

**所有页面和接口都要先登录**，例外只有登录页自己和**内置示例站**（`/demo`、`/story/{id}`）。

> 示例站为什么必须公开：`/api/preview` 是**服务端带外抓取**，它不会带用户的 cookie。
> 一拦，预览 `/demo` 抓回来的就是登录页 HTML，「试配置」这条路直接断掉。
> 内容是假数据，公开没有信息泄露。

> **安全前提，先读这段。**
> 默认 `HOST=0.0.0.0`，也就是**同一局域网内任何设备都能访问**，而密钥是在 HTTP body 里明文传的
> —— 同一 WiFi 下抓包就能看到。同时 `/api/run/test` 直接执行任意 Python，
> **所以这个密钥等价于本机 shell 权限，不是"看数据的口令"**。
> 只在可信网段这么跑；不想对局域网开放就设 `SF_HOST=127.0.0.1`。
> 要给不信任的网络用，得先上 TLS（哪怕自签）——`Secure` cookie 也才有条件开。

- 密钥：`config.AUTH_KEY`，**改掉默认值**，或者设环境变量 `SF_AUTH_KEY`
  （推荐：`config.py` 会进备份和仓库，写死等于把密码写进备份）。
  还在用默认值时，启动日志里会打一条提示。
- 有效期由服务端控制：`AUTH_IDLE_TTL`（默认 8 小时，每次操作续期）
  + `AUTH_MAX_TTL`（默认 7 天，从登录算，续期不能突破）。
- 会话存 `jobs/auth_sessions.json`，**服务重启不掉线**；`POST /api/auth/logout` 只撤当前会话。
- 连错 5 次开始锁：**60 秒起，每再错一次翻倍（120 → 240），封顶 300 秒**（上限由 `SF_AUTH_LOCK_MAX` 控制）。
  锁定期内**正确密钥也不收**（含 `X-Auth-Key` 头）。
  注意锁定期间请求直接被拒、**不计数**，所以必须「等锁过期后再错一次」才会进一级。

**限速的键是 IP**（`request.client.host`），不是 cookie、不是浏览器指纹：

- 同一台机器上浏览器、curl、脚本共用一个计数 —— 用 curl 试错会扣掉浏览器那边的额度
- 计数在内存（`auth_gate._FAILS`），**服务重启即清零**；会话表是落盘的，所以重启不会掉线
- 部署在反向代理后面时所有人共用一个 IP（因为读的是 TCP 对端地址，不看 `X-Forwarded-For`）。
  那种场景要用 uvicorn 的 `--proxy-headers` + `forwarded-allow-ips`，且**不能无条件信任** `X-Forwarded-For`

**脚本 / curl 用请求头，不用先登录**：

```bash
curl -H "X-Auth-Key: $SF_AUTH_KEY" http://127.0.0.1:$PORT/api/codes
```

这个头对页面路径也有效，所以浏览器里不能用它（导航请求带不了自定义头）。

会话过期时：页面请求 → 302 到 `/login?next=<原地址>`；接口 → **401 JSON**
（`{"detail": "未登录或会话已过期"}`）。前端 `static/auth.js` 包了一层 `fetch`，
任何接口回 401 就自动跳登录页并带上当前地址。

### 2.2 部署到容器时的三条硬约束

| 约束 | 原因 |
|---|---|
| **`jobs/` 必须挂卷** | 会话表存在 `jobs/auth_sessions.json`。代码 `COPY` 进镜像而 `jobs/` 没挂出来 → 每次重启所有人都要重新登录、脚本全 401 |
| **只能单副本** | 会话表、限速计数、`MAX_CONCURRENCY` 并发槽全是**进程内状态**。多副本会：登录落在 A、请求路由到 B 就 401；限速被绕过（换个容器接着试）；实际并发变成 N×3 |
| **时区要显式设** | 容器默认 UTC。「凌晨 0 点」若写 `0 0 * * *`，实际是北京时间 8 点。设 `TZ=Asia/Shanghai` 或把 cron 写成 UTC 时间 |

另外：`docker restart` 会杀掉正在跑的采集子进程。数据不会坏（入库是 `create` + 冲突跳过，
重跑会自动跳过已存在的行），但那一批会停在中途、拿不到 `done` 事件。**别把「清空限速计数」
当作定时重启的理由** —— 那个字典每 IP 只占一条几十字节的记录，攒不起来。

---

## 3. 接口

> 示例里的 `$PORT` = `config.PORT`（默认 5555，见 §2 顶部）；所有接口都要求登录，
> 脚本请带 `-H "X-Auth-Key: $SF_AUTH_KEY"`（见 §2.1）。

### 3.1 工作台（配置信息 / 采集数据）

| 方法 | 路径 | 说明 |
|---|---|---|
| `GET` | `/api/codes?q=&tag=&date=&date_field=&limit=&offset=` | 列表（含每份代码的 `list_count` / `detail_count`）；`q` 对名称 / 标签 / 备注 / `config_list.url` 包含匹配（大小写不敏感），`_id` 精确匹配（完整相等），`tag` 按标签包含（如 `tag=政策` 命中 `政策` / `政策>财政`），`date=YYYY-MM-DD` + `date_field=created_at\|updated_at\|last_run_at` 按对应时间前缀筛（格式错 400） |
| `POST` | `/api/codes` | **按名称保存**：同名即覆盖那一份（部分更新）。JSON 或纯代码 body，元信息可走 query |
| `GET` | `/api/codes/exists?name=` | 按名称查是否已有同名配置（保存前提醒用，回 `exists / updated_at / has_list / has_detail`） |
| `GET` | `/api/codes/{id}` | 取一份（`{id}` 就是 `sha256(名称)`） |
| `GET` | `/api/codes/{id}/doc` | **ES 里的原始文档**：`{found, index, id, version, source}`，首页「查看配置」用它 |
| `PUT` | `/api/codes/{id}` | 更新代码 / 配置（名称是主键，不在这里改） |
| `DELETE` | `/api/codes/{id}` | 删除，连带清掉它在 `sf_data_raw` 里的数据 |
| `DELETE` | `/api/codes/{id}/data` | **只删数据**：清掉它在 `sf_data_raw` 里的行，配置和代码保留（回 `{ok, lists, details, deleted}`） |
| `GET` | `/api/codes/export?ids=` | **导出配置**（CSV 下载，含代码正文 + 注入规则 + 配置快照）；`ids` 逗号分隔，不给=全部，上限 100，见下方「导出 / 导入」 |
| `POST` | `/api/codes/import` | **导入配置**（只接受导出格式的 CSV）；`?dry_run=1` 只预览不写库 |

**名称即主键**：`sf_codes._id = sha256(名称)`，文档里**不再存一份 `id` 字段**
（接口返回的 `id` 就是 `_id`，由服务端补上）。

`config_list` / `config_detail` 在库里是**对象**。接口这层两种写法都收（推荐直接给对象）：
`{"config_list": {"url": "..."}}` 或 `{"config_list": "{\"url\": ...}"}`（JSON 文本会被解析）。
旧名 `config_json` 已经拆成这两份，**传旧名会 400**（不做静默丢弃）。
`compose_list` / `compose_detail` 同理：库里是对象，接口收对象或 JSON 文本。
传空串等于 `{}`，传数组/坏 JSON 会被 400 拒掉。**PUT 是整体替换**该字段（不是合并），
所以删掉一个键保存后就真的没了。

- 同名再存就是更新同一份，不会堆出重复配置；
- 列表存一次只写 `code_list`、详情存一次只写 `code_detail`，**两者落到同一行、互不覆盖**；
- 代码（`code_list` / `code_detail`）和注入规则（`compose_list` / `compose_detail`）各自独立存，
  注入规则存的是 **CstComposer 配置对象**（保留 `{detail_url}` 这类占位符，运行时才渲染）；
- 名称只能用中文、字母、数字、下划线、短横线、点（1~64 字符），**不能有空格或其它特殊字符**；
- 改名 = 用新名称新建一份，旧的那份要用 `DELETE` 清掉；
- 三个**元信息**字段：`note`（备注）、`tags`（标签，数组或逗号分隔字符串都收）、
  `enabled`（是否启用）。它们不参与 updated_at / seq 的刷新 —— 改备注不算"配置被更新过"；
- 列表里的「启用」列**只展示**（`启用` 绿片 / `停用` 灰片），改它要去「查看配置」的表格里改 ——
  一列一个可点的勾选框，翻页、点名、点行都很容易误触，而这个开关将来是"批量运行跑不跑"的总闸。

#### 导出 / 导入（调试期换索引、清库前留底）

两个都是给「调试」用的：ES 索引结构一变就得清库重来，配置（尤其是代码）别丢。

- **导出**：`GET /api/codes/export?ids=a,b,c` → 触发下载 `spiderforge_codes_YYYYMMDD_HHMM.csv`。
  页面上点「导出」会开一个**导出配置弹窗**（表格本身不加勾选列）：列出最多 100 份配置，
  默认全选，可以按名称筛选、单独取消；弹窗底部按钮直接显示「导出 N 份」，点了就下载。
  不传 `ids` 就是全部（脚本用）。
  一行一份配置，列固定为
  `format_version, name, enabled, tags, note, code_list, code_detail, compose_list, compose_detail, config_list, config_detail, created_at, updated_at`；
  编码 **UTF-8 带 BOM**（不带 BOM 的话 Windows 上双击用 Excel 打开中文是乱码），
  所有格子 `QUOTE_ALL`（代码里的逗号/引号/换行不会串列）。对象类字段写成 JSON 文本。
- **导入**：`POST /api/codes/import`，body 就是那个 CSV 文件（`Content-Type: text/csv`）。
  - **必须是导出格式**：表头逐列比对（多一列少一列都拒），且每行 `format_version` 必须等于
    `spiderforge-codes/1` —— 宁可拒掉，也不做"半解析"（那会把配置写成空值）；
  - `?dry_run=1` 只解析不写，返回 `{total, created, updated, failed:[{row, name, why}]}`，
    前端用它弹「将新建 X / 覆盖 Y」的确认框；
  - 写库走**和 `POST /api/codes` 同一条路**（`check_name` → `_fill_config_from_code` →
    `store.import_code`），所以名称规则、配置补全都一样；
  - **同名覆盖**（这个功能存在的理由就是"清库后导回来"），`created_at` / `updated_at`
    按文件里的时间恢复，`seq` 按文件行序重排；
  - 单行不合格只跳过那一行，`failed` 里带**行号**（含表头，所以第一条数据是第 2 行）。

页面上在「配置信息」工具条右侧：`导出`（弹窗里勾选 → 下载）/ `导入`（选文件 →
  先 dry-run，再用**同一个确认弹窗**列出「新建 / 覆盖」清单 → 失败行弹窗逐条列原因）。

> 已知限制：Excel 单元格上限 32767 字符（脚本 2–5KB，安全）；别用 Excel 改完再另存回
> （它会改写引号/编码），要改就直接改 CSV 文本或用接口。

#### 程序化创建（AI 生成 / 人工批量）

`POST /api/codes` 不依赖页面，是「代码入库」唯一的写入口，body 支持三种形态：

| Content-Type | body | 归成 |
|---|---|---|
| `application/json` | `{"name": "x", "code_list": "..."}` | 按字段建（旧的 `code` / `detail_code` 仍认） |
| `application/json` | `"print(1)"`（纯字符串） | 整串当列表代码 |
| `text/plain` / 其它 | `print(1)`（整个 body） | 整串当列表代码 |

元信息可以走 query，省得把整段代码塞进 JSON：

```bash
# 传一个 .py 文件当列表代码（--url-query 会自动 URL 编码中文，curl ≥ 7.87）
curl -X POST "http://127.0.0.1:$PORT/api/codes" \
     --url-query "name=某站列表采集" \
     -H "Content-Type: text/plain" --data-binary @spider.py

# 传详情代码：body 落到 code_detail
curl -X POST "http://127.0.0.1:$PORT/api/codes?kind=detail" \
     --url-query "name=某站详情采集" \
     -H "Content-Type: text/plain" --data-binary @detail.py
```

**代码里必须有 `CONFIG`**（2026-12-10 起）。入库时后端会从代码里把 `CONFIG` 字面量取出来，
填进 `config_list` / `config_detail`（`config_*` 记的是这份代码「当初怎么配的」）。
取不到就直接 400，不让「配置悄悄存成 `{}`」那种记录进库：

```
code_list 里没有找到 CONFIG，无法推断配置。三种解法：
  1) 在代码里补上 CONFIG = {...}
  2) 显式传 config_list
  3) 传 allow_no_config=true 强制保存（config_list 会留空）
```

手写脚本确实没有 CONFIG 时，就加 `allow_no_config`：

```bash
curl -X POST "http://127.0.0.1:$PORT/api/codes" \
     --url-query "name=手写脚本" \
     --url-query "allow_no_config=1" \
     -H "Content-Type: text/plain" --data-binary @script.py
```

判定规则：

| 情况 | 结果 |
|---|---|
| 代码有 `CONFIG`，没传 `config_*` | 从代码取，再走 `_full_config_json`（内部 `generate(full=True)`）补成**完整配置**（默认值也写出来） |
| 代码有 `CONFIG`，也传了 `config_*` | 以传入的为准（那是生成页的真实来路） |
| 代码没有 `CONFIG`，没传 `config_*` | **400** |
| 代码没有 `CONFIG` + `allow_no_config=true` | 存，`config_*` 留 `{}` |
| 代码语法错误 | 400，带行号 |
| `CONFIG` 不是纯字面量（含变量/函数调用） | 400，要求显式传 `config_*` |
| `PUT /api/codes/{id}` 且库里已有 `config_*` | **不覆盖**（保护来路）；库里为空时补上 |

```python
import requests

PORT = 5555                 # = config.PORT
code = open('spider.py', encoding='utf-8').read()
res = requests.post(f'http://127.0.0.1:{PORT}/api/codes',
                    json={'name': '某站列表采集', 'code': code})
print(res.json())          # {"id": 1794..., "created": true, "code": {...}}
```

响应固定 `{"id", "created", "code"}`：`created=false` 表示这次是覆盖更新。

**批量重跑天然幂等**：名称相同就是同一份配置，直接再 POST 一次即可（`created=false` 表示这次是覆盖）。

```python
requests.post(url, json={'name': '某站列表采集', 'code': new_code})   # 覆盖同名那份
```

入库后的运行接口也是独立的：`POST /api/codes/{id}/run`（SSE）、
`POST /api/codes/{id}/compose`（注入入库代码）。三步走完就是「AI 出代码 → 运行 → 落库」：

```python
cid = requests.post(...).json()['id']                       # 1) 入库
comp = requests.post(f'.../api/codes/{cid}/compose',
                     json={'code': code, 'config': {'save': True}}).json()
requests.post(f'.../api/codes/{cid}/run',                   # 2) 跑，边跑边入库
              json={'code': comp['code'], 'type': 'list'}, stream=True)
rows = requests.get('.../api/data', params={'code_id': cid}).json()   # 3) 查
```

### 3.2 数据

| 方法 | 路径 | 说明 |
|---|---|---|
| `GET` | `/api/data?code_id=&keyword=&limit=&offset=&handled=&detail_status=&abnormal=&date=&publish_date=&detail_date=` | 采集数据，**一条 url 一行**；`keyword` 标题模糊匹配（列表/详情字段），URL 和 `_id` 精确匹配（整串相等）；`handled=1/0` 筛已处理/未处理，`abnormal=1` 筛异常（已处理且 `detail_status != 'ok.'`），`detail_status` 是状态码精确匹配（如 `ok.` / `skip:domain`），`date` 按入库日期（`created_at` 前缀，`YYYY-MM-DD`），`publish_date` 按发布时间（`payload_list.date_ts` 当天毫秒区间，`YYYY-MM-DD`，格式错 400），`detail_date` 按详情处理时间（`detail_at` 前缀，`YYYY-MM-DD`，格式错 400）；响应附 `stats`（`total / handled / unhandled / ok / abnormal`，与当前筛选条件同一口径：`abnormal` = 已处理且状态不是 `ok.`） |
| `GET` | `/api/data/{id}` | 单条（详情运行页取链接用，带派生的 `url` / `title`） |
| `GET` | `/api/data/{id}/doc` | ES 原始文档（「查看」弹窗下半部分） |
| `POST` | `/api/data/{id}/detail-status` | 手动改详情处理状态：`{"is_detail_handled": true\|false, "detail_status": "ok."}`（都可选；传 `is_detail_handled:false` 重置为未处理并清空状态码/时间） |

### 3.3 生成 / 预览

| 方法 | 路径 | 说明 |
|---|---|---|
| `POST` | `/api/generate` | 配置 JSON → `{code, warnings, filename}`，不落库。`full: true` 写全量 CONFIG，`comments: true` 保留注释（默认都不带） |
| `POST` | `/api/preview` | 用当前配置**真跑一次采集**，返回正文（点选 XPath 的原料） |

`/api/preview` 不是假请求：它生成一份「只采集不解析」的脚本，丢进子进程执行，
所以预览看到的 DOM 与真正采集用的是同一条链路。并发限 2（`PREVIEW_SLOTS`），
正文上限 6MB（超了截断）。

### 3.4 执行

拼装只认 **`code + config + params`**：

- `config` 就是 CstComposer 的配置本身（`hooks` / `header` / `strict` / `blank`），
  **不加任何平台自定义键**，原样喂给它；
- `params` 只用于替换 hook `code` 里的 `{detail_url}` / `{data_id}` / `{code_id}` / `{name}`
  占位符（换成语义等价的 Python 字面量），**不进 config**。缺参数直接 400，不静默跳过。

**操作本身写在根目录 `compose_ops.py`**，前端只负责列出来、把选中的 config 原样发回来。
要调 `strict` / `repeat` / `overwrite`，改那个文件里 `hooks[].code` 那一行的参数即可，
页面不用动。

锚点也由配置写死，平台不猜：生成器在脚本里**固定留两行标记**，hook 用 `line` + `contains`
把整行换掉 —— 列表/详情、同步/异步都一样，不依赖任何业务变量名：

```python
'*******import*******'      # 导入区之后、CONFIG 之前
'*******save*******'        # 保存点（列表在翻页循环里，详情在 row 之后）
```

标记是**字符串字面量、不是注释**：`strip_comments()` 会删注释和模块 docstring，
但不会删表达式语句，所以不勾「保留注释」时标记也在。

**config 里只写 CstComposer 的合法字段**（`hooks` / `header` / `strict` / `blank`，hook 里
`type` / `contains` / `where` / `code` / `nth` …），平台不往里加自定义键 —— 所以这份 config
拿去单独调 `compose()` 也原样成立。

| 方法 | 路径 | 说明 |
|---|---|---|
| `GET` | `/api/compose/ops?kind=list\|detail` | `{ops: [{label, kind, note, config, needs}]}`；**顺序即顺序，第一个是默认** |
| `POST` | `/api/codes/{id}/compose` | `{code, config, params}` → 注入后的临时代码（不执行、不存储） |
| `POST` | `/api/codes/{id}/run` | `{code, type, data_id, timeout, apply_store_compose, params}` → SSE |
| `POST` | `/api/run/test` | 不依赖代码库，直接跑一段代码 → SSE（生成页的「运行测试」） |

`code` 传空串时回落到库里存的那份（`type=list` 用 `code_list`，`type=detail` 用 `code_detail`）。

**注入由谁做，看 `apply_store_compose`**（两条路互斥，不会注入两次）：

| 场景 | 请求 | 谁注入 |
|---|---|---|
| 前端已拼好（老行为，默认） | `code` = 拼装后的代码，不传 `apply_store_compose` | 没人，服务端原样执行 |
| 用库里存的规则 | `apply_store_compose: true`，`code` 传**原文**（空则用库里的） | 服务端读 `compose_list` / `compose_detail` 注入 |

第二种是给外部程序（`forge_kit` / 未来的 `forge_runner`）用的：读一份配置、按它自己存下的规则跑，
不用复刻前端那套"先 compose 再 run"。`params` 就是渲染 `{detail_url}` 这类占位符用的，
缺参数会 400 并说清缺哪个。库里没存规则时，`apply_store_compose` 自动退化成"原样执行"。

SSE 事件（前端 `editor.js` 就认这几个）：

| event | data | 说明 |
|---|---|---|
| `start` | `run_id / timeout / started_at` | 子进程已起 |
| `log` | `line / partial / t` | 一行输出；`partial=true` 表示还没换行，客户端要拼接 |
| `item` | `index / title / url` | 子进程 `@@EVENT@@` 回传的一条入库记录 |
| `ping` | `t` | `: ping` 注释帧，空闲 10s 一次 |
| `error` | `message / traceback?` | 执行异常或超时 |
| `done` | `run_id / status / error / exit_code / duration / item_count` | 结束（`status`: done / error / timeout / stopped） |

流开始**之前**的错误：`400` 没给代码、`404` 代码不存在、`429` 并发已满。

### 3.5 页面与元信息

| 方法 | 路径 | 说明 |
|---|---|---|
| `GET` | `/` `/list` `/editor` `/detail` `/readme` `/snippets` `/auth-lib` | 七个页面（`static/*.html` 原样投递；`/` 是工作台首页，`/readme` 是项目文档阅读页——默认 README.md 使用说明，`?doc=detail` 读 DETAIL.md 技术细节；`/snippets` 是代码片段库，`/auth-lib` 是请求授权库） |
| `GET` | `/api/snippets?keyword=&tag=&limit=&offset=` | 代码片段列表（不含 `content` 正文；附全部标签 `tags`） |
| `GET` | `/api/snippets/{id}` | 取一条片段（含 `content`） |
| `POST` | `/api/snippets` | 新建片段（`title` 必填；ES 自动 `_id`，允许同名多条） |
| `PUT` | `/api/snippets/{id}` | 更新片段（整体替换 title/content/note/tags/lang） |
| `DELETE` | `/api/snippets/{id}` | 删除片段 |
| `GET` | `/api/snippets/export` | 导出全部片段为 JSON 文件（`title/note/tags/lang/content`） |
| `POST` | `/api/snippets/import` | 导入 JSON（顶层数组或 `{items:[...]}`，逐条新增；跳过非法条目并在 `failed` 里说明） |
| `GET` | `/api/auth-lib?keyword=&limit=&offset=` | 请求授权列表（不含 `content`）；按 `updated_at` 倒序 |
| `GET` | `/api/auth-lib/{id}` | 取一条请求授权（含 `content` / `is_valid`） |
| `POST` | `/api/auth-lib` | 新建请求授权（`name` 必填、`content` 任意字符串、`is_valid` 默认 `true`；ES 自动 `_id`） |
| `PUT` | `/api/auth-lib/{id}` | 更新请求授权（整体替换 name/content/is_valid） |
| `DELETE` | `/api/auth-lib/{id}` | 删除请求授权 |
| `GET` | `/api/auth-lib/export` | 导出全部请求授权为 JSON 文件（`name/content/is_valid`） |
| `POST` | `/api/auth-lib/import` | 导入 JSON（数组或 `{items:[...]}`，逐条新增；非法条目进 `failed`） |
| `GET` | `/config` | 老地址，307 跳到 `/list`（书签不断） |
| `GET` | `/demo?page=` `/story/{id}` | 内置示例站（列表可翻页 / 详情页） |
| `GET` | `/api/readme?doc=readme\|detail&meta=1` | 项目根目录 `README.md`（默认）或 `DETAIL.md`（`doc=detail`）的原文 + 修改时间（实时读盘，`no-store`；`meta=1` 只返回时间，页面轮询用） |
| `GET` | `/api/health` | 健康检查：永远 200，`{app, es:{ok,error,url,cluster,version}}` |
| `GET` | `/api/meta` | `counts`（codes / lists / details / rows）+ 子进程解释器 + 并发上限 |
| `GET` | `/api/trends?end=&days=` | 首页「采集趋势」：近 `days` 天（默认 30，1~90）按天统计配置新增 / 列表入库 / 详情入库 / 每日发布（`publishes`，按 `payload_list.date_ts` 当天）；`end` 空=今天，非法日期 400；返回 `dates / configs / lists / details / publishes / totals`；首页分成 4 张独立折线图（配置新增 / 列表入库 / 详情入库 / 每日发布，各自纵轴互不压扁）；趋势页「刷新」会把基准日期重置回今天再重取；图上的节点可点击，直接跳到对应列表并按那一天筛（配置新增→更新时间、列表入库→入库时间、详情入库→详情时间、每日发布→发布时间） |
| `GET` | `/api/config` | 生成器默认值、可用引擎、内核版本 |

**ES 挂了会怎样**

- 页面照常打开（`/`、`/list`、`/editor`、`/detail`、`/readme`、`/snippets`、`/auth-lib` 都是静态投递，不依赖 ES）；
- **只有真要读写 ES 的接口返回 503**，body 是 `{detail: "ES 状态异常：…", es:{ok:false,…}}`：

  | 拦（503） | 放行（照常工作） |
  |---|---|
  | `/api/codes*`、`/api/data*`、`/api/trends`、`/api/meta`、`/api/snippets*`、`/api/auth-lib*` | `/api/generate`（配置 → 代码） |
  | | `/api/preview`（加载页面，抓目标站） |
  | | `/api/run/test`（快速测试，不查库） |
  | | `/api/config`、`/api/health` |

  也就是 **ES 挂着也能生成代码、加载页面、跑一段代码看看**，只是存不进去、读不出数据。
  判定在 `run.py:_needs_es()`，白名单 `ES_API_PREFIXES` 之外的接口一律放行（新增接口默认不受 ES 影响）。
- 前端右下角浮出一条红色提示条：「无法连接 Elasticsearch · 连不上 http://127.0.0.1:9200
  （服务没启动？）· 启动 ES 后会自动恢复」，带「重试」按钮；表格区换成一句同样的说明；
- **ES 起来后不用重启应用**：前端每 4~5 秒探一次，恢复后绿条闪 2 秒自动消失，
  首页还会自动把当前页数据重新拉一遍（挂的时候表是空的）；
- 探测是 1 秒 TTL 缓存 + 1.5 秒超时 + 不重试，且用**独立 client**，
  不会把业务连接池打进冷却，也不会在 ES 挂着时刷一屏 traceback。

> 本项目只依赖 Elasticsearch，**与 Kibana 无关**：代码里没有 `kibana` 引用，也不连 5601。
> Kibana 只是同一台机器上另开的看图工具，它启动慢只会和 ES 抢磁盘/CPU，不影响本项目的判断逻辑。

**配置进库的四条路**（前端入口三条 + 导入）：

| 入口 | 能做的事 | 会落库吗 |
|---|---|---|
| 首页「+ 可视化新建」 | 选「列表采集」进 `/list`、选「详情采集」进 `/detail` | ❌ 只生成，不落库 |
| `/list`、`/detail` 可视化 | 填地址 → 加载页面 → 点选容器与字段 → 生成代码 → 跳编辑页 | ❌ 只能「运行测试」 |
| 首页「代码运行」（裸 `/editor`，**不带参数**） | 直接粘贴代码 → 跑通 → 保存；顶部「类型」可切列表页 / 详情页（切换会写进 `?type=`） | ✅ 保存时直接存 |
| 编辑页「保存到配置」 | 生成页带来的代码试跑无误后存进库 | ✅ 主入口 |
| 首页「导入」 | 把导出的 CSV 导回来（同名覆盖） | ✅ 直接写库，不经编辑页 |

可视化生成的代码能不能进库，取决于**它跑没跑通**：生成页只保证「配置能出代码」，
真跑起来对不对得在编辑页看；在那里点保存，后端会从代码里的 `CONFIG` 提取
`config_list` / `config_detail` 快照（和裸 `/editor` 保存同一套逻辑；含无法静态提取的变量/函数调用时
会提示确认后仅保存代码），编辑页顶部的「引擎 / 解析」读的是生成页带来的元信息。

> 2026-12-12 删掉了首页的「代码创建」弹窗：它和裸编辑页做的事完全一样（粘贴代码 → 保存），
> 却多维护一套名称校验/覆盖确认。现在裸 `/editor` 就是那条路，入口按钮叫「代码运行」。
> 后端没有为它保留任何专用接口 —— 它用的一直是和编辑页同一个 `POST /api/codes`
> 和 `/api/codes/exists`（现在 `exists` 只给编辑页的名称提示用）。

### 3.6 单独调用（不起服务）

生成、注入、执行三件事都能脱离 FastAPI 直接调 —— 走 `forge_kit.py`，它和 Web 层是同一份实现：

```python
import forge_kit as kit

built = kit.generate({"url": "https://example.com/list",
                      "parse": {"mode": "lxml", "item_xpath": "//li",
                                "fields": [{"name": "title", "expr": "./a/text()"}]}})
code = kit.compose(built["code"], op="入库")["code"]      # op 也接受下标，1 = 入库
result = kit.run(code, code_id="", timeout=120)            # 不给 code_id 就只打印、不入库

print(result["status"], result["item_count"])
```

想边跑边处理日志就用 `kit.iter_events(...)`，事件和 SSE 那套同名（`start/log/item/error/done`）。

边界（早期技术说明 §6 定的）：`forge_kit` / `proc` / `exec_compose_cst` / `forge_core` / `platform_api`
**都不 import fastapi / starlette / pydantic**，只需要 `elasticsearch` + `libcst` + 采集引擎。
`forge/__init__.py` 和 `exec/__init__.py` 用惰性导入保证这一点 —— 只 import 子模块不会把 Web 栈拖进来。

## 4. 前端约定

### 4.1 两个 tab 的筛选与跳转

两个 tab（配置信息 / 采集数据）共用一套规矩：

- **筛选**：关键字（350ms 防抖；标题模糊匹配，URL / `_id` 精确匹配）始终显示；配置下拉 + 详情处理状态
  （全部 / 未处理 / 已处理 / 异常）+ 状态码输入框（精确匹配）默认收起，点搜索框旁的「筛选」按钮
  展开 / 收起（有生效条件时按钮高亮并显示数量，点统计数字或从配置跳转会自动展开）；**日期筛选不在工具栏**，
  直接点数据表里「发布时间」「入库时间」两列的年月日触发（再点同一个日期取消，工具栏出现
  「发布时间：… ×」「入库时间：… ×」提示条）；**配置信息页**的「上一次成功运行」「更新时间」两列年月日
  同样可点，按 `last_run_at` / `updated_at` 筛配置（工具栏出现「上次成功运行：… ×」「更新时间：… ×」）；
  任何条件变化都从第 1 页重新查；
  每页条数 30/50/100（默认 30）；分页条显示「第 x / y 页 · N 条」，右侧按钮依次为第一页 / 上一页 / 页码 / 下一页 / 最后一页；
- **跳转**：点配置名 → 采集数据（按配置筛）；点数据行的「所属配置」→ 采集数据（按配置筛）；
  点数据行标题 → 打开「查看」弹窗；点 URL → 浏览器打开原网页；
- **采集趋势可点**（4 张独立图，值为 0 的节点不跳）：配置新增趋势 → 配置信息页按「更新时间」= 那一天筛；
  列表入库趋势 → 采集数据页按「入库时间」= 那一天筛；详情入库趋势 → 按「详情时间」
  （`detail_date`，`detail_at` 前缀）= 那一天筛；每日发布趋势（按 `payload_list.date_ts` 统计）→ 按
  「发布时间」(`publish_date`) = 那一天筛；跳转后工具栏出现对应提示条；
- **跳转必须清旧条件**：换 tab 前把关键字、日期、精确标签都清掉，再把页码归零。
  不清的话「配置 A + 上次搜的词」会叠在一起，跳过去是空表还不知道为什么；
- **加载只发一次请求**：`switchTab()` 自己会按当前条件加载，所以跳转函数只负责
  「设好条件 → 切 tab」，**不要再调 `loadXxx(0)`**（否则先发一遍旧条件的请求，
  响应乱序时还会把正确结果盖掉）。

**悬停复制**：`static/copycell.js` 只扫描标了 `.cp-allow` 的 `table tbody td`，给「有内容、没按钮」的
单元格挂一个悬停出现的 `⧉`，点一下复制。默认只有纯展示文本列开放：配置信息的「名称 / 备注」、
采集数据的「标题 / 所属配置」；数字、标签、操作列不会有复制按钮（新增可复制列时给对应 td 加
`class="cp-allow"`）。

跳过这些：序号列、操作列（`.ops`）、带按钮的格、`已处理/未处理` 标签、空值和 `-`。
复制内容是单元格文本（URL 列取到的就是链接）。按钮用 `event.stopPropagation()`，
不会连带触发整行的「跳转」或「打开链接」。

「查看」弹窗（数据行）把 `payload_list.fields` / `payload_detail.fields` 摊成「字段名 / 值」两列
（下半部分是该条文档的 ES 原始 JSON）：

- 短文本直出，URL 变蓝色链接，空值显示 `-`；
- 数组用 `、` 连接（元素是对象则格式化成代码块）；
- 超过 260 字或含换行 → 单独的可滚动代码块；
- 每行悬停出现 `⧉` 复制该值；底部「查看原始 JSON」折叠保留原文。

### 4.2 输入框默认带「清空 ×」

`static/clearable.js` + `clearable.css` 四页共用，页面里不用单独写：

- 自动扫描 `input[type=text/search/number/url/email/tel/password]` 与 `textarea`，包一层
  `.clr-wrap` 并在右端插入一个 ×；**有内容才显示**，点一下清空并派发 `input` / `change`
  （页面自己的防抖搜索、代码生成照旧会跑）；
- `readonly`、`disabled`、`[hidden]` 自动跳过；显式不想挂的加 `data-no-clear`
  （编辑页的 CodeMirror `#code` 就是，清掉整段代码太危险）；
- 有 `MutationObserver` 盯着，**动态新增的输入框（字段行、KV 行）也会自动挂上**——
  以后新加输入框不用做任何事；
- 布局不受影响：包裹层会从原输入框继承 `flex` / `min-width`（搜索框保持原宽度、
  地址框仍然撑满），数字框的上下箭头去掉了，免得和 × 打架；
- 页面代码直接写 `.value` 之后想立刻让 × 出现，调 `window.clearableSync()`。

### 4.3 ES 挂了要有提示（状态条）

`static/esstatus.js` + `esstatus.css` 四页共用，页面里只加一行 `<script>`：

- **默认不轮询**：打开页面探一次 `GET /api/health`，之后只在接口 503 或点提示条上的「重试」时再查
  （`config.HEALTH_POLL` / 环境变量 `SF_HEALTH_POLL=1` 才回到 4~5 秒一轮的常驻轮询）。
  探一次也能区分两种故障：拿不到响应 → **后端没起来**；200 但 `es.ok=false` → **ES 连不上**（最常见）；
- 右下角浮出提示条，不占布局、不遮内容；文案会说明「生成代码 / 运行测试仍可用」，
  ES 恢复后转绿停留 2 秒自动消失；
- 页面自己的 `api()` 收到 **503** 时可以直接 `window.esStatus.check(true)`，
  提示条立刻出现，不用等下一轮轮询（首页已经这么接）。注意只有**要读库**的接口才会 503，
  所以「跑一段代码」不会误触发这条提示；
- 恢复时会 `dispatchEvent('es:restored')`，页面可监听它把数据重新拉一遍
  （首页就是靠这个把配置列表和采集数据刷回来的）。

### 4.4 编辑页的三种身份（saved / generated / direct）

三种入口对应三个模式，顶部按钮的显隐不一样：

| 参数 | 模式 | 顶部能看到哪些按钮 |
|---|---|---|
| `?id=X` | saved，已入库 | 重置 / 保存 / 入库 / `</>` / `?` 全都在 |
| `?test=1` | generated，生成页带来的代码 | **只留「保存到配置」和运行**，其余全隐藏 |
| 无参数 | direct，空手进来（加载演示代码） | **只有运行**；改动代码后才出现「保存到配置」 |

没有数据库身份时，重置 / 保存 / 入库 / 预览源码 / 入库说明这些点了也没有实际效果，
干脆不显示；点「保存到配置」拿到身份后，`applyMode()` 会把它们放出来。

直接打开 `/editor`（无参数）加载的是演示代码，这时「保存到配置」也不显示——免得把 demo
存进库；一旦改了代码它就出现，想临时存一段手写代码也随时可以。

**保存与重置都会先和数据库对比**：内容一致就直接提示「已是数据库中的代码」；
不一致弹 diff 弹窗（红色删除、绿色新增、标明起始行），确认后才真正写库 / 恢复，
取消则什么都不动。

「保存到配置」是个页面内弹窗（不是浏览器 `prompt`）：填名称、实时提示名称规则与
「是否已有同名配置」，按钮文案会跟着变成「保存」或「覆盖保存」。

弹窗顶部还有「**存成哪一半**」：列表代码 / 详情代码，默认跟着当前页面类型走，可以改。
选了「详情代码」保存后，页面会就地切成详情模式（URL 带 `?type=detail`、文件名变
`_detail.py`、出现「详情 URL」行），后续运行 / 勾选入库都按详情处理。直接打开 `/editor`
手写一段代码时，就靠这个选项决定存到哪一半。

**「额外操作」也在弹窗里**（2026-12-10 起，从顶栏搬过来）：

```
存成哪一半   [列表代码] [详情代码]
额外操作     [入库 ▾]
             存入 compose_list      ← 落点提示，选「无」时显示「不存规则」
```

理由：没有数据库身份时，这个下拉唯一的用途就是「保存时带哪份注入规则」，作用点就在保存这一下；
放顶栏既不生效又容易被忽略（以前还要弹一个 confirm 提醒选它，现在选择就在眼前，confirm 删了）。

在弹窗里改「存成哪一半」会**连带切换页面类型**（走的还是 `setCodeType()`），所以下拉选项
立刻换成对应类型的那套——避免把列表的 `save_rows` 规则存进 `compose_detail`。

saved 模式下顶栏**仍然显示**「额外操作」：那时候它决定「这次运行要不要写库」，是运行时的事。

在测试页点「保存到配置」后就地转成 saved 模式：URL 换成 `?id=X`，「入库」开关和
`</>` 预览立刻可用，不用再开新页面。

### 4.5 字段行的「真实值」预览

解析字段每行下面有一行灰色小字，显示**按当前规则取到的第一条真实值**：

- `/list`：取数据容器的第一条记录，字段的相对 XPath 就在这个节点上算；
  `/detail`：整页 XPath，直接在整个文档上算；
- 改 XPath / 类型 / 属性名后约 450ms 自动重算，不用跑一遍才知道规则对不对；
- 取属性会显示属性值；`href` / `src` 按页面 base 补成**绝对地址**（和入库后的值一致）；
- 三种状态：`→ 值`、`取不到值（检查路径或属性名）`（橙色）、`取值出错：…`（XPath 语法错）；
- 纯前端：iframe 里 `document.evaluate` 算一次，`postMessage` 回填，**不请求后端**；
- 没锚定容器时显示「先锚定数据容器」。

点选只产出**一种写法**：容器内优先按 class 找唯一命中（`.//a[contains(@class,"title")]`），
找不到才退回结构路径（`./h2[1]/a[1]`）。以前那个「智能 / 结构 / 列表」三选一已经去掉 ——
实际使用中基本只点默认那个，多一个开关只增加选择成本。

### 4.6 详情页的「详情 URL」

详情编辑页顶部有一行 `详情 URL`，有两种取址方式：

| 状态 | 地址哪来 | 能不能改 | 运行用哪个 |
|---|---|---|---|
| 勾选「实时详情」（默认） | 进页面时按 `?id=` 取一次这一行的 `url` | 只读，改不动 | 该记录里的链接 |
| 取消勾选 | 自己填 | 可编辑，带清空 × | 就填的这个 |

这一行只有「标签 + 输入框」，没有刷新按钮和来源提示：地址在进页面时取一次，
要换就取消勾选自己填（或整页刷新重新取）。

- 取消勾选后会先用「配置里的 url → 代码里的 `"url"`」兜一个值，一般不用自己敲；
- 站内相对地址（`/story/1013`）会自动补成绝对地址，否则子进程里的 requests 会报
  `MissingSchema`；
- **取不到这条数据也不拦人**：`id` 失效（配置删了会级联删数据、或用了旧链接）时
  只写一行 `[live]` 提示并自动取消勾选、转成手动填，运行照旧能跑；
- 没有 `id` 的详情编辑页（比如从「配置信息」直接进）也照样显示这一行，手填即可。

页面 HTML 都是 `Cache-Control: no-cache, must-revalidate`：改了前端刷新即生效，也不会
因为浏览器拿着旧页面而用上过期的链接参数。

### 4.7 编辑页的「改动标记」（对比数据库版本）

带 `?id=` 进来的编辑页（saved 模式），代码区左侧会实时标出**相对数据库那一版**改了哪些行：

| 标记 | 含义 |
|---|---|
| 绿底 `+` | 新增的行 |
| 黄底 `~` | 改过的行（同一段里既有删又有增） |
| 红竖线 `-` | 这里删掉了行（删除的行已经不在编辑器里，只能标在相邻行） |

- 顶部统计 `~3 · +1 · −1`：点一下跳到下一处改动（循环），跳到的行会闪一下；
  完全一致时显示「与库一致」；
- 设置菜单（右上角齿轮）里可以关掉「改动标记」，偏好存 `localStorage['forge.run.diff']`；
- **基准是数据库里的那一版**，不是「上次本地保存」：刷新页面照样能看出改了哪些行；
  保存成功 / 重置 / 列表↔详情切换后自动换基准（详情看 `code_detail`，列表看 `code_list`）；
- 实现上只给行加 class 和 gutter marker，**不动文档内容**：不污染撤销栈，不影响光标、
  搜索和滚动位置；
- 逐行对比用行级 LCS（同一段删+增算一处「修改」）。文件特别大（> 约 2000 行）时
  退回「只比首尾」，避免几十 MB 的表格，统计会注明是粗略对比；
- 库里那一栏是空的（比如新建配置还没写详情代码）时不显示标记 —— 编辑器里那段
  「这个任务还没有详情页代码…」的提示注释不该被标成「新增」。

顶栏那个 pill 只显示「行 X, 列 Y」；**选中字数浮在代码区右下角**（选中时出现，取消选中或
焦点离开编辑器即收起）。它字数一多就会把后面的按钮挤走，所以不进顶栏。

两个已知限制：① 基准是**打开页面时**那一版，另一个窗口同时改了库里的代码这里看不出来；
② 删除的行只标位置不显示内容，想看删了什么还是点「保存」前那个 diff 弹窗。

### 4.8 元信息条（类型 / 引擎 / 解析）

编辑页顶部那条 `类型 列表页▾ 引擎 requests · 同步 解析 lxml + XPath` 里，**引擎和解析是从代码里的
`CONFIG` 读的**，类型是**可选的下拉**：

| 显示 | 来源 | 说明 |
|---|---|---|
| 类型（下拉） | `?type=` ↔ 页面状态 | 2026-12-10 起可改。它决定四件事：**额外操作有哪些**、运行方式、文件名、注入规则存 `compose_list` 还是 `compose_detail` |
| 引擎 · 同步/异步 | `CONFIG["engine"]` | 异步靠 `async_mode=True` 或代码里的 `asyncio.run(` |
| 解析 | `CONFIG["parse"]["mode"]` | → `lxml + XPath` / `json` / `仅采集` |

改类型统一走 `setCodeType()`：写回 URL、刷新元信息、**重新拉 `/api/compose/ops?kind=`**
（列表是「无 / 入库」，详情是「无 / 实时详情 / 实时详情+入库」）。

之前类型是只读标签、ops 只在初始化时拉一次，于是切到详情后下拉还停在列表的操作上，
保存时会把 `save_rows` 那套规则写进 `compose_detail`——详情脚本没有 `MARK_SAVE` 锚点，注入是空的。
目标地址降级成这一格的悬浮提示（`title`）。

所以从「配置信息」点进来的 `?type=list&code_id=…` 页面，和从生成页跳过来的 `?test=1` 页面显示一致；
在编辑器里把 `"engine"` 改成 `curl_cffi`，约 300ms 后顶栏就跟着变。

代码里没有 `CONFIG`（手写脚本 / 很早以前的旧配置）时才退回保存时留下的 `config_list` / `config_detail`。
**不能反过来**：`config_*` 是「生成那一刻」的快照，代码改过它就过期了，
用它优先会出现「代码里写着 curl_cffi、顶栏还显示 requests」。

### 4.10 链接（代码区 Ctrl+点击 / 日志区直接点）

| 位置 | 行为 |
|---|---|
| 代码区 | 代码里的 `http(s)://…` 加虚线下划线；**按住 Ctrl（Mac 为 ⌘）变蓝，点一下在新标签页打开**。普通点击只是移动光标，不影响编辑 |
| 日志区 | 日志里出现的 URL 直接是链接（蓝色下划线），点一下在新标签页打开 |

- 代码区的链接是 `markText` 挂上去的，**不改文档内容**，所以撤销、光标、搜索都不受影响；
- 按住 Ctrl 时整个代码区的链接一起变蓝（`body.link-mode`），松开或窗口失焦就恢复；
- 链接只认 `http` / `https`，行尾的 `,` `;` `)` `"` 这类标点会自动去掉；
- 代码里最多标 300 处（正常脚本几个到几十个），日志流式输出时等整行收完再统一链接化。

### 4.11 点选预览太宽时的底部滑条

目标站比预览区宽时（政府站常见 1200px 固定布局），预览区底部会出现一条横向滑条：

- 拖动滑块、或点轨道空白处，都能左右移动；滑块长度按「可见宽 / 内容宽」自动算；
- 内容不宽时自动隐藏（换页时会把上一页撑出来的宽度清掉）；
- 滑条会**让开右下角的代码面板**（按面板实际宽度算右边距，面板折叠后自动占满整行）；
- 滑条是自己画的（`.hscroll`），不依赖原生的 `overflow` 滚动条 —— headless / overlay
  环境下原生横向滚动条根本不绘制，靠它等于没有。

实现链路：iframe 里的 picker（`ForgePicker.runtime`）测出 `documentElement.scrollWidth`
比视口宽时 `postMessage({type:'size'})` → 父页面给 `#frame` 设 `min-width` 把 iframe 撑到内容宽度
→ 外层 `.frame-scroll` 负责滚动 → `hscroll.js` 同步滑块位置与拖动。

### 4.9 查找（Ctrl+F）

代码区按 `Ctrl+F`（macOS `⌘F`）在右上角弹出查找条，**输入框自动聚焦**，边打字边出结果：

- `3/14` 实时显示「当前第几处 / 共几处」，没有命中时显示红色「无结果」；
- `↑` `↓`、`Enter` / `Shift+Enter`、`F3` / `Shift+F3` 都能上下跳，到末尾自动绕回；
- 当前那条橙底，其余命中淡黄；命中超过 500 处只高亮前 500 处（计数仍是全量）；
- `Esc` 关闭、清除高亮、焦点回到编辑器；打开时若编辑器里选中了一小段文字，会自动填进输入框；
- 查找条开着时改代码，命中数会跟着刷新（220ms 防抖）。

没用 CodeMirror 自带的 Search 对话框：它打开后焦点还在页面上（要再点一下输入框），
也没有命中计数和上下跳转按钮。

顺带说一句首帧：CodeMirror 接管之前，`#code` 是原生 `textarea`（浏览器默认白底小框，
刷新时会闪一块白），现已按代码区配色铺满；`<head>` 里还有一段 `html{background:…}`
兜底（并按 `forge.run.light` 选深/浅），所以刷新和首次进入都不会白闪。

### 4.12 删除配置的两个按钮（删除数据 / 删除全部）

配置信息 tab 的「删除」弹窗把两件事拆开，都要求**手打这份配置的名称**，两个按钮才可点：

> 以前是手打固定词「确认删除」。2026-12-01 改成本身名称：固定词打多了会形成肌肉记忆，
> 连名字都没看就删掉了；打名称必须先把「我删的是哪一份」读进去。名称比较会 trim、忽略大小写。


- **删除数据**（红描边）：只清它采到的数据（`sf_data_raw` 里归它的行），**配置和代码保留**，
  之后还能用同一份代码重跑；接口 `DELETE /api/codes/{id}/data`，回 `{ok, lists, details}`
  删掉的条数，toast 如实报出来；
- **删除全部**（红实心）：配置 + 代码 + 入库数据一起删（`DELETE /api/codes/{id}`）。

说明区先报「已入库 X 条数据，其中 Y 条已采详情（其他配置的数据不受影响）」——**条数用青色
等宽 pill（`.del-num`）单独抠出来**，灰正文里一眼就能看到要删多少；再分别讲清两个按钮
各删什么，最后一行红字提醒都不可恢复。**不要给这个弹窗加 Enter 快捷删除**：
两个按钮语义不同，误按回车就整份删掉了；也不能点遮罩关闭（`#mDel` 在
`index.html` 底部 `$$('.modal')` 的排除列表里，要填内容，误关一次就得重填）。

### 4.13 「数据条数」列的两个数（`详情/列表`）

配置表那一列写的是 `已采详情 / 数据行`（例如 `3/18` = 18 行里 3 行采了详情），
**详情在前**：详情才是"加工过的成品"，列表行是原料，先看成品有多少。
两个数来自 `CodeStore._fill_counts()`：同一个索引上做两次 `exists` 过滤后的 `terms` 聚合
（`payload_detail` / `payload_list`），所以行数 = 有列表数据的行，不含只有详情的行。
任一非零就上绿标签，全零显示灰 `0/0`。

#### 「上一次成功运行」列（`last_run_at`）

配置信息表在「启用」和「更新时间」之间新增一列，直接显示 `GET /api/codes` 返回的
`items[].last_run_at`（`YYYY-MM-DD HH:MM:SS`）；没跑过是空串，前端显示 `-`。
这个值由**列表入库**时 `platform_api._mark_last_run()` 写回 `sf_codes`（每进程序列只写一次）；
只跑详情/测试不更新它。

---

### 4.14 退出登录

后端一直有 `POST /api/auth/logout`（不只是清 cookie，会 `revoke()` 掉服务端会话，
token 从此失效），但**前端从来没有调用它的地方**——2026-12-10 补上。

首页 / 列表页 / 详情页顶栏右侧多了「退出」按钮：

```js
// auth.js 里事件委托，页面不用各写 JS
document.addEventListener('click', async (ev) => {
  const btn = ev.target.closest('#btnLogout');
  ...
  await raw('/api/auth/logout', { method: 'POST' });
  location.href = '/login';
});
```

- 用 `raw`（未被包装的 fetch）：登出永远 200，不必走「401 就跳登录」那套
- 网络断了也照样跳登录页，cookie 由服务端/浏览器清
- **编辑页故意没加**：那里有未保存的代码，误点退出会丢工作。要加得配确认弹窗

顺带：登录页补了 favicon。用**内联 data URI**，不引用 `/static`——`/static` 要登录才能拿，
未登录时浏览器请求会拿到一段 HTML 当图片解析，图标还是坏的。

### 4.15 代码片段库（`/snippets`）

editor 右上角「代码片段」按钮（新标签页打开）进入的独立参考代码库；数据存 ES 独立索引
`sf_snippets`，和配置/采集数据完全无关，也不参与采集流程。

- 字段只有 5 个：`title`（必填）、`content`（代码正文）、`note`（说明/适用场景）、
  `tags`（标签数组）、`lang`（`python` / `javascript` / `text`，只影响编辑区高亮）；
- `_id` 由 ES 自动生成，**允许同名多条**；列表按 `updated_at` 倒序；
- 页面：左侧列表（关键词搜标题/说明/标签 + 标签下拉筛选），右侧编辑（CodeMirror、保存/复制/删除）；
  支持 `/snippets?id=…`、`/snippets?title=…` 定位；有未保存修改时切换/关闭会提醒；`Ctrl+S` 保存；
- 导入导出：JSON 数组（`title/note/tags/lang/content`），导出走 `/api/snippets/export`；
  导入逐条新增（不按标题合并），非法条目跳过并在结果里列出原因；
- 接口见 §3.5，权限同其它页面（需登录；ES 不可用时 `/api/snippets*` 返回 503）。

### 4.16 请求授权库（`/auth-lib`，`sf_auth`）

editor 右上角「请求授权」按钮（挨着「代码片段」，新标签页打开）进入的独立凭据库；数据存 ES 独立索引
`sf_auth`，和配置/采集数据完全无关，平台不解析 `content`、也不自动把它塞进采集请求——**`content` 就是一串
由使用者自己在代码里决定怎么用的字符**（登录体 / Cookie / Token / 任意串）。

- 字段先只有 3 个：`name`（必填）、`content`（任意字符串，只存不索引）、`is_valid`（bool，默认 `True`），
  外加 `created_at` / `updated_at`；
- `_id` 由 ES 自动生成，**允许同名多条**；列表按 `updated_at` 倒序；列表接口不返回 `content`；
- 页面同片段库模板：左侧列表（搜索名称）+ 保存/复制/删除，右侧 CodeMirror 编辑名称与内容、勾选是否有效；
  支持 `/auth-lib?id=…`、`/auth-lib?name=…` 定位；有未保存修改会提醒，`Ctrl+S` 保存；
- 导入导出：JSON 数组（`name/content/is_valid`），导出 `/api/auth-lib/export`；导入逐条新增，
  非法条目跳过并列出原因；
- 接口见 §3.5，权限同其它页面（需登录；ES 不可用时 `/api/auth-lib*` 返回 503）。

## 5. 配置

### 5.1 环境变量（`config.py` 是唯一读取处）

| 变量 | 默认 | 说明 |
|---|---|---|
| `SF_HOST` | `0.0.0.0` | 监听地址。**默认对局域网开放**，密钥走明文 HTTP（见 §2.1 的安全前提）。只想本机用就设 `127.0.0.1` |
| `SF_PORT` | `5555` | 端口 |
| `SF_MAX_CONCURRENCY` | `3` | 同时跑几个采集（`jobs.slots` 用它建信号量） |
| `SF_DEFAULT_TIMEOUT` | `300` | 单次运行默认超时（秒） |
| `SF_MAX_TIMEOUT` | `1800` | 超时上限 |
| `SF_PREVIEW_SLOTS` | `2` | 「加载页面」预览的并发 |
| `WORKER_PYTHON` | 自动找 `.venv` | 执行子进程的解释器 |
| `SF_AUTH_KEY` | 见 `config.AUTH_KEY` | **登录密钥**（见 §2.1）。`config.py` 会进备份，用环境变量更安全；具体值不在文档里复述 |
| `SF_AUTH_IDLE_TTL` | `28800`（8 小时） | 无操作多久失效（每次操作滑动续期） |
| `SF_AUTH_MAX_TTL` | `604800`（7 天） | 从登录算的硬上限，续期不能突破 |
| `SF_AUTH_FAIL_LIMIT` | `5` | 连错几次开始锁（按 IP） |
| `SF_AUTH_LOCK_SECONDS` | `60` | 起始锁定时长 |
| `SF_AUTH_LOCK_MAX` | `300` | 锁定时长上限：`min(SECONDS * 2^n, 本值)` → 60 → 120 → 240 → 300 |
| `PLATFORM_ES_URL` | `https://127.0.0.1:9200` | ES 地址（子进程也读它）；本机 ES 开了 TLS，所以是 https |
| `PLATFORM_ES_KEY` | 内置 ApiKey | ES ApiKey（base64，`id:key` 的编码） |

### 5.2 `config.py` 常量

| 常量 | 值 | 说明 |
|---|---|---|
| `BASE_DIR` / `STATIC_DIR` | 项目根 / `static` | 路径基准 |
| `RUNNER` / `JOBS_DIR` | `runner_child.py` / `jobs/` | `JOBS_DIR` 用来拼子进程的虚拟文件名（不创建该文件），**也是会话表 `auth_sessions.json` 的落盘位置**（这个会真建目录） |
| `POLL` / `PING_EVERY` | `0.1` / `10.0` | 队列轮询间隔 / SSE 保活间隔 |
| `ES_TIMEOUT` / `ES_MAX_RETRIES` | `57` / `3` | ES 客户端超时与重试 |
| `ENGINE_LABELS` | requests / curl_cffi / httpx / pwr_render | 引擎展示名 |
| `AUTH_KEY` / `AUTH_COOKIE` | `sf-change-me-2026` / `sf_session` | 登录密钥（见 §5.1 的 `SF_AUTH_KEY`）/ 会话 cookie 名 |
| `AUTH_IDLE_TTL` / `AUTH_MAX_TTL` | `8 小时` / `7 天` | 无操作失效 / 硬上限 |
| `AUTH_FAIL_LIMIT` / `AUTH_LOCK_SECONDS` | `5` / `60` | 限速参数（键是 IP）；60 起翻倍，封顶 300 |
| `AUTH_SESSION_FILE` | `jobs/auth_sessions.json` | 会话表；容器里必须挂卷（§2.2） |
| `AUTH_HEADER` | `X-Auth-Key` | 脚本免登录通道的请求头名 |

`worker_python()`：优先 `WORKER_PYTHON`，其次项目内的 `.venv`、项目同级的 `.venv`，最后当前解释器
（两种位置都认，所以 venv 放 `spiderforge/.venv` 或 `spiderforge/../.venv` 都能用）。

### 5.3 子进程环境

`config.child_env()` 统一加：`PYTHONIOENCODING/PYTHONUTF8=utf-8`、`PYTHONUNBUFFERED=1`、
`PYTHONPATH=BASE_DIR`（让子进程能 `import platform_api` / `forge_core`），
并把 `127.0.0.1`、`localhost` 塞进 `NO_PROXY`——机器上挂着系统代理时，
打内置示例站会被拦成 502（踩过）。

### 5.4 依赖与 ES

`requirements.txt` 四段（环境要求 **Python ≥ 3.13**，最终形态跑 Docker 容器）：

| 段 | 内容 |
|---|---|
| 服务本体 | `fastapi`、`uvicorn[standard]`、`pydantic` |
| 存储 | `elasticsearch>=8.19,<9`（和服务端 8.x 对齐，9.x 客户端不稳） |
| 采集内核 | `requests`、`curl_cffi`、`httpx`、`lxml`（`pwr_render` 复用 requests 调远程渲染服务，无新增依赖） |
| 可选 | `fake-useragent`（随机 UA） |

采集内核这几项都是**延迟导入**（在 `HttpxFetcher.__init__` / `XPathParser.__init__` 里才 import），
所以缺了不影响启动。但**三个本地引擎要都装**：页面上的卡片都能点，少装一个就会在运行时报
`ModuleNotFoundError: No module named 'httpx'`（踩过）。

`fake-useragent` 是唯一可以真不装的：`random_useragent()` 有 `ImportError` 兜底，
会打一句「没装 fake-useragent，已忽略 CONFIG['fake_useragent']」然后退回默认 UA。

ES 在 `F:\es\elasticsearch-8.15.5`，**开了 security + TLS**（自签证书，`get_client()` 已
`verify_certs=False`，所以走 `https://` 直连，不用装 CA）：

```bash
F:/es/elasticsearch-8.15.5/bin/elasticsearch.bat      # 控制台启动
F:/es/kibana-8.15.5/bin/kibana.bat                    # 可选，看数据用（5601）
```

> 2026-11-30 换到这台的记录：`config.py` 里原来那个内置 ApiKey 属于已删除的 8.19.23 集群，
> 换成当前集群后失效了。用 `elasticsearch-reset-password -u elastic -a` 重置超管密码，
> 再建了一个只给 `sf_*` 读写 + `cluster:monitor` 的专用 ApiKey 写回默认值。
> 同一天把三个索引按正确 mapping 重建过（老索引里 `id` / `code_id` 是 long，写 sha256 会 400），
> 老数据当时用 `_reindex` 备份过（`sf_*_bak_1130`），后来结构再改时已确认不再需要、删掉了。

**索引不用手动建。** `store.init()` 用 `store_utils.MAPPINGS` 建 `sf_codes / sf_data_raw / sf_snippets / sf_auth`，
建出来就是**显式 mapping**（不是等写入时动态推断）：

- `payload_list` / `payload_detail` → **object + `dynamic: false`**：记录形状统一是 `{fields, config}`，
  字段只在 payload 里；只显式映射 `fields.title` / `fields.url` / `fields.date` / `fields.content`
  四条路径（`keyword`），所以 `payload_list.fields.url` 能 `term` 精确查、能排序；
  用户随便加的字段只存不索引（不会撑爆 mapping）
- `code_id` / `code_name` / `detail_status` / `detail_at` / `created_at` → `keyword`，`is_detail_handled` → `boolean`（`seq` 已从 `sf_data_raw` 砍掉，只保留在 `sf_codes` 里）
- `sf_snippets`（代码片段库，独立索引）：`title`（text + keyword 子字段）、`note`（text）、`tags` / `lang` / `created_at` / `updated_at`（keyword）、`content`（text, `index:false` 只存不索引）
- `sf_auth`（请求授权库，独立索引）：`name`（keyword）、`is_valid`（boolean）、`created_at` / `updated_at`（keyword）、`content`（text, `index:false` 只存不索引）
- `meta` → **object + `dynamic: true`**（留给外部程序的开放字段，2026-12-16）：平台只在列表入库时
  初始化 `{}`；不读、不校验、不定义结构，也不参与任何查询/展示。
- `code_list` / `code_detail` / `config_list` / `config_detail` / `compose_*` → 按原样（配置类）
- `compose_list` / `compose_detail` → **object + `dynamic: false`**：只存不索引。
  `hooks` 是「代码字符串组成的数组」，映射它没有查询价值，所以故意不给 properties ——
  既能从 `_source` 里按结构化看，又不会撑 mapping。
- `config_list` / `config_detail` 例外：它们是 **object**，但不是全动态 —— `dynamic: false` + 只显式映射
  `url` / `method` / `fetch.lib` / `parse.mode` 四条路径。这样能写
  `term: {"config_list.fetch.lib": "httpx"}` 这种点号查询，又不会因为各站的
  `data` / `fields` 子键各不相同而把 mapping 撑爆（实测：一条配置全动态会生成 13 个字段；
  `data` 一个站是对象、另一个站是字符串时，第二条直接 `document_parsing_exception`）
- `number_of_replicas: 0` —— 单节点集群，不设 0 索引永远 yellow

三个时机都会触发（都幂等）：

1. 服务启动、ES 可达时（`lifespan` → `store.init()`）；
2. ES 从挂变活时（`es_health()` 里 `was_ok=False → True` 补一次）；
3. 采集子进程首次写库时（`platform_api._es()`）。

索引已存在但缺字段（比如后来才加的 `detail_status`）会走 `put_mapping` 补齐 ——
同名字段同类型重复 PUT 是合法的。

**换一个全新的 ES** 只需要改 `PLATFORM_ES_URL` / `PLATFORM_ES_KEY`，索引会自己建；
那个 ApiKey 需要有 `cluster:monitor`（探活）、`indices:create/manage`、`read/write` 权限。
唯一要注意的是：如果新 ES 上**已经有人手工建过同名索引、且字段类型不一样**（比如 `seq` 建成了 text），
`put_mapping` 会因类型冲突失败，这种情况得先删掉冲突的索引（`sf_codes / sf_data_raw / sf_snippets / sf_auth` 里对应那个）让它重建。

---

## 6. 原理

### 6.1 闭环

```
/list、/detail  点选配置 ──生成──> 「运行测试」打开编辑页（无身份，只能跑）
                                          │
                                    确认跑通 │ 
                                          ▼
                             编辑页「保存到配置」──> sf_codes（就地转成 saved）
                                          │ 勾选「入库」
                                          ▼
                              运行 ──compose──> save_rows ──> sf_data_raw
/          工作台 ── 查 sf_data_raw（列表 + 详情一条文档）
```

### 6.2 生成契约（本项目最关键的一处设计）

> **CONFIG 只写「偏离默认」的键。** 生成器拿 `forge_core.DEFAULTS` / `PAGE_DEFAULTS` /
> `PARSE_DEFAULTS` 做比较：和默认值一样的就不写（`method=GET`、`engine=requests`、空的
> `headers/params/cookies/data`、`timeout/retries/verify_ssl` …），运行期由
> `normalize_config()` 兜底，**行为完全一致**。最简配置的 CONFIG 从 23 行降到 9 行。
> 需要"看到全部可调项"时给 `/api/generate` 传 `full: true`（页面上的「完整配置」勾选框），
> 那份会把默认值也写出来，`fields` 里也把 `kind` / `attr` / `many` 摊开。
>
> **一个例外必须常写**：`page.end`。它本身没有默认值（省了等于只抓一页），
> 而且外部批量程序常用 `value` hook 直接改它。
>
> 其他「外部可能要改」的参数（`delay` / `timeout` / 随机 UA）**不需要**常写：
> 用 `stmt` hook 在 CONFIG 后面补一句 `CONFIG.update({"delay": 2.5})` 即可，
> 已存在的键也能被它覆盖 —— 见 §6.3 的「补丁式覆盖」。
>
> `browser_url` 不再生成：那是平台点选/预览用的概念，生成的脚本只认真正发起请求的 `url`。
>
> **注释默认关**：`comments: false`（默认）时生成的代码里既没有 `#` 注释，也没有顶部那段
> 三引号说明（保留 shebang，它是解释器指令）。两样都由 `forge_utils.strip_comments()` 处理：
> 模块 docstring 用 ast 定位后整段删（`_drop_module_docstring`），`#` 注释用 `tokenize` 按列裁
> —— 不是正则，字符串里的 `#` 不会误伤；删完连续空行压到最多两行。`run()` 自己的单行
> docstring 不算"说明性注释"，保留。
>
> 副作用：没有 docstring 就没有「生成时间」，同一份配置两次生成**字节完全一致**，可以 diff。
>
> 要带说明就传 `comments: true`（页面上的「保留注释」）。
>
> **两处「省略」会丢信息，反推时必须能还原**（2026-12-10 修）：
>
> 1. `kind=attr` **不是**默认值（默认是 `text`），但精简 CONFIG 也不写它 —— 信息由 `expr`
>    结尾的 `/@xxx` 表达。从代码反推配置时 `_fields_of()` 用 `_infer_kind()` 还原成
>    `kind=attr, attr=xxx`。不还原的话，「生成页存的」和「直接粘贴代码保存得到的」
>    `config_list` 会长得不一样（前者 `attr`、后者 `text`）。
>    显式写了 `kind: text` 但 expr 以 `/@x` 结尾的不动 —— 那是用户真配错了，交给校验提示。
> 2. `parse` 块可能**整块缺失**（详情代码的 CONFIG 就只有 `url` + `fields`）。`generate()`
>    不能因为缺 `parse` 就判成 `mode=none`，那会把字段整个丢掉（`fields: null`）。
>    现在的规则：**有字段就是 `lxml`，一个字段都没有才是「仅采集」**；显式写 `mode` 的照旧尊重。

生成器产出的脚本固定为 `CONFIG + before_save() + run()`，两处**必含标记行**：

```python
'*******import*******'          # 顶层：导入区之后
        '*******save*******'    # 循环里：每页数据打印完之后
```

**`before_save(row)` 是留给用户的位置**（默认 `return normalize_row(row, kind='list' / 'detail')`）：
默认就把约定字段归一 + 补默认值——和入库 `prepare()` 走同一个 `validators._conventions()`，
所以 editor 跑测试打印出来的（hook 后）和入库写进 ES 的是同一份值（2026-12-15）。
它在 `validators.prepare()` **之前**逐条调用，所以也能救回一条本来会被丢掉的记录 ——
比如给相对地址补协议、或者 POST 接口用 `uri + id` 拼出可访问地址。自定义时**原地改
`row['fields']`** 并 `return normalize_row(row, kind=…)`（或自己填全）；返回 `None`
（或任何假值）表示这条不入库；抛异常会打印原因并跳过（`strict=True` 才中断）。
`normalize_row` 只归一不拒绝（url 不合法原样留着，由入库 `prepare()` 整条拒）；
入库侧校验与兜底始终保留：hook 不调 `normalize_row` 时日志里仍会出现「字段不合格已填默认值」。
**分工**：`normalize_row` 只负责填充（缺字段时顺手在 `row['_filled']` 记下填了哪几个，内部键、
不进 `payload`/ES，不打印）；提示由生成脚本的打印行显示、校验由入库 `prepare()`/`save_*` 负责。
右侧测试输出行尾会标 `← date 已填默认值`（详情是 `pprint` 前一行 `! date 字段不合格，已填默认值`）；
`save_rows` / `save_detail` 也把 `_filled` 并入「字段不合格已填默认值（本页）」统计，
`strict=True` 照旧把这类行算「将填默认值」问题（整页不入）。

> 为什么不内置"清洗规则"：清洗是业务判断，只有个别站需要；塞进平台等于把配置入口
> 越堆越多（早期定位规划文档的边界表就是这个结论）。也不引 pydantic —— `platform_api` 跑在子进程里，
> 依赖边界只有「标准库 + elasticsearch」，而且 pydantic 的"不合法就抛"和本项目
> "能修就修、修不了跳过并说明"的原则冲突。真需要强 schema，用户在自己的 hook 里用。

脚本每采完一页打一行摘要，用 `'*' * 23` 夹住，**带这次请求的网络耗时**
（`fetcher.last_elapsed`）：只累计 `_send()` 本身花的时间，**不含** `CONFIG["delay"]` 的等待，
也不含重试之间的 sleep；重试多次会把每次尝试的网络时间加起来。

```
*********************** page: 1 cost: 0.437s data_count: 25 api: https://…/zntg.html ***********************
  1. 2026年度重点项目申报指南 | https://…/qy2026.html | 2026-01-19
  2. 关于组织申报 2026 年度重点研发计划的通知 | https://…/qy2026_2.html | 2026-01-18
*********************** page: 2 cost: 0.582s data_count: 25 api: https://…/zntg_2.html ***********************
all done ✔
```

所以这个数字可以横向比较不同站点/时段，`delay` 调大也不会把它撑大。
想知道「这一页总共花了多久（含 delay、含解析）」，在脚本外面自己套一层
`time.perf_counter()` 即可。

| 场景 | 日志 |
|---|---|
| 详情页（成功） | 一行 `*********************** cost: … detail_status: ok. ***********************`，再 `pprint` 那条记录（字符串超 77 字截断加 `...`） |
| 详情页（请求失败） | **不 return**：把 `detail_status` 改成错误哨兵原文，继续走解析→默认值→（入库模式）`save_detail` 落库；状态行打 `detail_status: RequestSendError: …` / `ProxyError` / `StatusCodeError: 404` |
| 详情页（`content` 有问题） | 请求成功但：① 没配 `content` 字段 → `ContentError: not configured`；② 配了 `content`、expr 未命中（值为 `None`）→ `ParserError: <content 的 expr>`；③ expr 命中但值为空串/空白/`[]` → `ContentError: no valid data`；默认值照常补、照常入库，日志打印 `content 字段不合格，已填默认值` |
| 详情页（跨主域，`accept_different_domain=False`） | 不发请求：`detail_status: DomainError: <详情 host> != <列表 host>`，耗时 0s；默认值照补、照常入库（占位 content + handled=true） |
| 只采集（`parse.mode=none`） | `*********************** chars: 29163 cost: 0.423s api: … ***********************` |
| 空页收尾 | 打一行 `data_count: 0` 的摘要后 `break`（不算异常，`status=done`）；JSON 模式下 `json_root` 缺键 / 为 `[]` / 为 `null` 都算空页（`null` 或字符串等非对象节点会被跳过，不产出假记录） |

耗时来自内核：`BaseFetcher.get_data()` 在每次 `_send()` 前后计时并累加到
`self.last_elapsed`（请求失败/超时也计），脚本读这个属性即可；不要把它和
`time.perf_counter()` 的总耗时混用。

`compose` 的「入库」开关认的就是那两行标记：

- `'*******import*******'` → 换成 `from platform_api import save_rows, paging_stop`
- `'*******save*******'` → 换成：

  ```python
  save_rows(page_rows, strict=False, overwrite=False, repeat=1, before_save=globals().get('before_save'))  # strict=严格校验（默认 False） / overwrite=覆盖已有 / repeat=连续几页没新增就停
  if paging_stop():      # 连续几页没新增 → 停止翻页（增量采集）
      break
  ```

  **每采完一页就写库**，中断时前面的页已保留；`paging_stop()` 的判定见 6.5。
  这行日志末尾带**写 ES 这一次的耗时**（`time.perf_counter()` 夹住 `bulk`，`refresh` 也算在内）：

  ```
  saved 6 (created 6 updated 0 conflict 6)   cost: 0.03s
  ```

  详情同理：`详情已入库: <url>   cost: 0.24s   detail_status=ok.`（只算 `es.update` 那一下）。
- 找不到标记直接 `400`，绝不把代码插到文件末尾
- 没勾选时临时代码 = 编辑框原文（逐字节相同）

详情页（`type=detail`）同样两个标记：`'*******import*******'` → `from platform_api import save_detail`，
`'*******save*******'` → `save_detail(row, overwrite=False, before_save=globals().get('before_save'), detail_status=locals().get('detail_status', 'ok.'))`。
详情脚本的 import 区自带 `from platform_api import detail_list_domain`，`run()` 开头
`CONFIG['_list_domain'] = detail_list_domain()` 后再 `build_fetcher(CONFIG)`（列表脚本没有这步）。

详情的处理结果码：新生成的详情模板统一调用 `row, detail_status = parse_detail(CONFIG, content)`
（`cs_utils/detail_tools.py`，`parse_detail` 内部延迟 import `forge_core.build_parser` / `is_error` 并做解析兜底）；
`save_detail` 里 `locals().get(..., 'ok.')` 是为了老脚本没有这个变量时不报 `NameError`：
- `is_error(content)` → `detail_status = content`（错误哨兵原文，如 `RequestSendError: …` /
  `StatusCodeError: 404`），请求错误时不再拿哨兵去解析，直接返回兜底行；
- 请求成功时只有「**配了 `content` 字段且解析出有效数据**」才是 `'ok.'`，否则按 `row['fields']['content']` 判定：
  - `content_field is None`（配置里没有 content）→ `ContentError: not configured`；
  - `content_value is None`（expr 没命中）→ `ParserError: <content 的 expr>`；
  - `content_value` 为空串 / 纯空白 / `[]`（expr 命中了但没有效数据）→ `ContentError: no valid data`；
  请求错误优先；详情只管 `content`，其它字段没命中不影响状态
  （XPathParser 区分「没命中 → `None`」和「命中但空 → `''`」）；
- `parse_detail` 内部 `next(build_parser(CONFIG)(content))` 抛异常 / 无记录时兜成空 `fields` 行，不中断；
- 之后打一行 `*`*23 夹住的 `cost: … detail_status: …` →
  `normalize_row` 补默认值 → 入库模式 `save_detail` 落库（占位 content + `is_detail_handled=true` +
  对应状态码）。`before_save` 补默认时打印 `content 字段不合格，已填默认值`。
老配置（2026-12-22 之前保存的代码）仍内联旧版判定逻辑，运行不受影响；重新生成/保存后才换成精简模板。
要自定义跳过/结果码，直接改模板里 `detail_status` 的值即可。

「实时详情」**不保存**，只用 `value` hook 把 `CONFIG['url']` 换成页面上那条链接：

```python
{'type': 'value', 'path': "CONFIG['url']", 'code': '{detail_url}', 'where': 'replace'}
```

`before_save=globals().get("before_save")` 里的 `globals()` 是给老脚本兜底的：
生成器现在一定会产出 `before_save`，但 2026-11-30 之前存的代码里没有这个函数，
用 `globals().get()` 就自动退化成 `None`（不调用），不会 `NameError`。

字段约定：解析器统一产出 `{fields, config}`，整条进 `payload_list` / `payload_detail`；
**`fields.url` 是唯一硬要求**（`_id` 去重、列表↔详情关联都靠它），缺失或不是 http(s)
绝对地址（`javascript:void(0)` 这类）整条拒绝入库；约定字段缺失时按归属补默认值
（列表 `title` / `date`，详情只有 `content` 占位），不丢数据（没得去重）。`url` 是 href 字段时按 `abs_url` 补成绝对地址。

#### 代码里的 `expr` 是「最终 XPath」

生成页（`/list`）填的是**元素路径**（`./a[1]`）+ 取值方式（`kind` / `attr`），
生成器写代码时会补属性：`./a[1]` + `attr=href` → `./a[1]/@href`。

但**在编辑器里改 CONFIG 时没人再补**——运行时就是 `xpath(expr)`，所以：

| 代码里的 expr | 实际结果 |
|---|---|
| `./a[1]/@href` | ✅ 取 href 属性 |
| `./a[1]` | ⚠️ 取 `<a>` 的文字（链接会变成「站点地址 + 标题」） |
| `./a[1]/href` | ❌ 找 `href` 子元素，命中 0 个 → 空值 |

为了少踩这个坑，`XPathParser` 会把写歪的 expr **自动拉正**（只针对 `kind=attr`
且 expr 里没有 `/@` 的字段），并打一行日志说明改成了什么：

```
[parser] url 的 XPath 已按「取属性 href」规范化：./a[1]/href → ./a[1]/@href
```

已经写了 `/@` 的一律不动（那是明确指定的属性，猜错更麻烦）；JSON 字段不受影响。

字段其实**只需要 `name` 和 `expr`**：取值只看 expr（`@attr` 直接返回属性字符串），
`kind` / `attr` / `many` 都可以省。必须写的只有两种情况：

| 情况 | 写法 |
|---|---|
| 要 HTML 片段而不是文字 | `{"name": "content", "expr": "./div[1]", "kind": "html"}` |
| 要全部命中（值是列表，进 `payload` 的 `fields`） | `{"name": "tags", "expr": ".//span", "many": true}` |

`kind: "attr"` 在运行时**不参与取值**（只用于「这个字段是不是链接、要不要补绝对地址」），
所以写了 `kind=attr` 却没把 `/@attr` 写进 expr，会取到文字 —— 就是上一节那个坑。

生成器输出的代码也按这个规则来，只写偏离默认的参数：

```python
"fields": [
    # 标题
    {"name": "title", "expr": "./a[1]/@title"},
    # 正文
    {"name": "body", "expr": "./div[1]", "kind": "html"},
    # 标签
    {"name": "tags", "expr": ".//span", "many": True},
],
```

`kind=text` / `kind=attr` / `attr` / `many=false` 全部省略（它们不影响取值），
只保留 `kind=html` 和 `many=true` 这两种真正改变行为的。

**vendor 同步**：`exec/vendor/cst_composer.py` 与作者的原始项目
（`练习/其它/aaa其他/代码被代码二次编辑/libcst实现/`）**同一份源码**，不是 fork。
以前文档写"原样拷入不改"，2026-11-30 发现一个 bug 后在两边同时修了，所以改成
"与上游同源、改动要回同步"：

- 修的问题：`stmt` hook 认不出**带类型注解的赋值**（`CONFIG: dict[str, Any] = {...}` 是
  `cst.AnnAssign`，而 `_hit_stmt` 只列了 `Assign` / `AugAssign`）。后果是"在 CONFIG 后面
  插一行"永远报「一处都没命中」。`value` hook 那边本来支持，属于两边不对称；
- 改动：`_hit_stmt` 加 3 行 `AnnAssign` 分支；ast 实现（`ast_composer._match_stmt`）同样补齐，
  两边行为保持一致；
- 同步规则：**以后改 `vendor/cst_composer.py` 必须同时改上游**，反之亦然，改完跑
  `pytest`（上游 184 条用例）。

### 6.3 执行链路

```
客户端                FastAPI 主进程                    子进程（worker_python）
  │ POST /{id}/run        │                                    │
  │──────────────────────>│ 抢并发槽 → job_id                  │
  │                       │ Popen(runner_child.py)             │
  │                       │──── spec（含代码）走 stdin ────────>│ 读 spec
  │                       │                                    │ linecache 灌源码
  │<── start ─────────────│                                    │ exec(compile(...))
  │<── log / item ────────│<── 两个读线程按块喂队列 ────────────│ print / @@EVENT@@
  │<── done ──────────────│ 进程退出（或超时/断连杀树）→ 释放槽 │
```

- 代码不落盘：spec 走 stdin；traceback 靠 `linecache` 虚拟文件名（`jobs/<run_id>.forge.py`，
  磁盘上没有这个文件）
- 停止 = 断开连接：每 100ms `is_disconnected()`，看到断连就杀整棵进程树
  （Windows 用 `taskkill /F /T`）
- 并发超上限立刻 `429`，不排队；**单进程运行，别开 workers**（信号量和 `JOBS` 都是进程内状态）

### 6.4 数据表与去重

```sql
sf_codes   (_id = sha256(名称), name, created_at,
            -- updated_at / seq 只在「内容」变了才刷：code_* / compose_*
            -- （只改 config_list / config_detail 不算更新，免得配置看起来"刚动过"）
            updated_at,
            config_list,     -- 列表页生成时的完整配置（**对象**，不是 JSON 文本；可点号查询）
            config_detail,   -- 详情页生成时的完整配置（同上；和 config_list 各存一份）
            code_list,       -- 列表页采集代码（原始，未注入）
            code_detail,     -- 详情页采集代码（原始，未注入）
            compose_list,    -- 列表的运行期注入规则（CstComposer 配置，**对象**）
            compose_detail,  -- 详情的运行期注入规则
            last_run_at,     -- 「上一次成功运行」：列表入库时由 platform_api 写入（YYYY-MM-DD HH:MM:SS）
            note,            -- 备注：这配置是干嘛的 / 有什么坑（text，不索引）
            tags,            -- 标签数组（keyword，可 terms 查询 / 聚合）
            enabled,         -- 是否启用（bool，默认 false；手动打开后参与批量调度）
            interval,        -- 采集间隔秒（int，默认 3600，范围 60 ~ 2592000；「查看配置」里可改）
            next_run_at,     -- 下一次可跑时间（13 位毫秒时间戳；0 = 立即到期。列表 runner 只挑
                             -- enabled=true 且 next_run_at <= 当前毫秒 的配置；停用→启用会置 0，
                             -- 改 interval 按 last_run_at + 新间隔重算；第一页保存 / runner 每轮结束推进）
            seq)           -- 注意：名称是主键，`_id` 就是 sha256(名称)
                            -- 不再存内部 `id` 字段（外层 `_id` 已经够了，存两份只会不一致）

sf_data_raw (code_id,           -- 首个采到它的配置 id
            code_name,         -- 列表入库时从 sf_codes.name 带过来的配置名称快照（详情不写；
                               -- 老文档没有，读侧回查 sf_codes 兜底）
            payload_list,      -- 列表那次采的 {fields, config, date_ts}（没有就是 null）
            payload_detail,    -- 详情那次采的 {fields, config}（没采就是 null；详情不写 date_ts；
                               -- 列表行的 content_from_list 自动带回时也会写这里，config={}）
            created_at,        -- 列表首次入库时间（详情不会刷它）
            updated_at,        -- 详情最后一次入库时间
            is_detail_handled, -- 详情是否被 save_detail 处理过（bool；列表入库写 false，save_detail 写 true）
            detail_status,     -- 详情处理结果码（keyword；save_detail(detail_status=…) 传入，默认 'ok.'；
                               -- 普通列表入库**不写**；列表内嵌详情 content_from_list 自动带回时会写；
                               -- 自由字符串如 'skip:domain' / '404'）
            detail_at,         -- 最近一次详情处理时间（save_detail / mark_detail_status 写）
            meta)              -- 开放字段（object，dynamic=true）：列表入库写 {}；留给外部程序热更新
            _id = sha256(https 化的 url)        -- 一条 url 一条文档
```

`payload_list.date_ts` 是 long（`date` 的 13 位毫秒时间戳），列表接口**默认按它降序**（最新发布在前，
`date_ts=0`/缺失排最后；同时间再按 `created_at` 降序、`url` 升序兜底）；
`payload_list.fields.date` 仍然是 keyword（`YYYY-MM-DD HH:MM:SS`）。列表约定字段是
`title` / `url` / `date`（`content` 只属详情，列表不兜底也不保证有这一项，见 §6.6）。

**`_id` = `sha256(url)`，一条 url 一条文档。** 算之前会把协议统一成 `https://` ——
`http://a.com/x` 和 `https://a.com/x` 是同一个页面，不该存两份。这条规则带来的后果要知道：

- 列表和详情**共用同一条文档**：列表写 `payload_list`、详情写 `payload_detail`，
  「详情处理完 → 标已处理」不再需要跨表回写，状态就在同一个文档上；
- **列表去重交给 Elasticsearch**：`bulk` 用 `create`，同一个页面第二次写进来时 ES 返回
  **409**（`version_conflict_engine_exception`）。**撞 409 一律跳过、不覆盖**（先到先得，
  一条数据只归第一个采到它的配置），只在日志里计入 `conflict`。
  要刷新已在库的列表数据，显式传 `overwrite=True`（script 只替换 `payload_list`）。

- **详情状态模型（2026-12-16 改）**：两个字段各管一件事——
  `is_detail_handled` = 这条数据**是否被 `save_detail` 处理过**（列表入库时是 `false`）；
  `detail_status` = **处理结果码**（由 `save_detail(..., detail_status='…')` 传入，默认 `'ok.'`
  = 请求+解析都正常的默认流程；自由字符串，错误/异常/跳过都靠它表达，不再有 `detail_error`）：
  - `'ok.'`：**唯一正常**——配置了 `content` 字段，并且解析出了有效数据（非 `None` / `''` / `[]`）；
  - `RequestSendError: …` / `ProxyError` / `StatusCodeError: 404`：请求失败（`is_error`，模板直接写 `content`）；
  - `RenderError: …`：`pwr_render` 浏览器渲染引擎失败（渲染服务不可达 / 渲染超时 / 页面脚本失败 / 返回无 html）；
  - `ParserError: <content 的 expr>`：请求成功但 `content` 字段的 expr 未命中（值为 `None`；模板里判定，不是框架硬编码；详情只管 content）；
  - `ContentError: not configured` / `ContentError: no valid data`：没配 `content` 字段 / expr 命中但值为空串、纯空白或 `[]`；
  - `DomainError: <详情 host> != <列表 host>`：详情链接与列表页**主域**不一致且 `accept_different_domain=False`（默认）——fetcher 不发请求直接返回这个哨兵（模板按 `is_error` 处理）；
  - `skip:domain` 等：用户自定义/`mark_detail_status(...)` 写入。

**详情跨主域开关 `accept_different_domain`**（2026-12-17，默认 `False`）：写在 CONFIG 里，
生成器只在它为 `True`（或 `full=True`）时写进脚本。详情模板在 `build_fetcher(CONFIG)` 前调
`platform_api.detail_list_domain()` 取**当前数据行**的列表页 host（`payload_list.config.url`），
塞进内部键 `CONFIG['_list_domain']`；fetcher 调 `get_data()` 时若开关为 False 且两边**主域**
（注册域，`api.xxx.com` 与 `www.xxx.com` 都算 `xxx.com`；`.gov.cn` 这类两段后缀整段保留）不同，
直接返回 `DomainError: …`，不发请求、不 sleep、`last_elapsed=0`。没有 `PLATFORM_DATA_ID` /
查不到列表地址时 `_list_domain=''`，不拦截。用户想放行跨域详情，把
`CONFIG['accept_different_domain']` 设成 `True` 即可。

  | 行状态 | `save_detail(overwrite=False)` | `save_detail(overwrite=True)` |
  |---|---|---|
  | `is_detail_handled=false` | 写入（置 true + status + detail_at） | 写入 |
  | `is_detail_handled=true` | 跳过（不改任何字段） | 二次更新（覆盖 payload_detail + 刷新状态） |

  写入只改详情那几个字段（`payload_detail` / `is_detail_handled` / `detail_status` /
  `detail_at` / `updated_at`），`payload_list` 和 `created_at` 一律不碰。
  **定位文档只用 `PLATFORM_DATA_ID`**（`sf_data_raw._id`，从数据行运行/批量传 `data_id`）；
  `detail_url` 只用于发请求、日志和 content 相对链接补全，不再参与 `_id`。
  `save_detail` 遇到任何非正常情况都 `raise ValueError`：缺 `PLATFORM_DATA_ID`、
  before_save 抛异常或返回空、数据行不存在、content 过不了校验（如超过 512KB）。
  （详情链路**不要求 `PLATFORM_CODE_ID`**，也不校验 `code_id` 归属 —— 文档由 data_id 唯一确定。）
  不建「只有详情」的孤儿文档。
- 删配置时连带删掉「归属」它的数据（按 `code_id` 一次 `delete_by_query`）。
- `created_at` 只在**列表**首次写入时落，之后不再变；详情另有 `updated_at`。
- **`meta` 是留给外部程序的字段**（默认 `{}`，仅在列表入库时写入）：本项目不定义结构、
  不读取也不修改它（详情 `save_detail` / 列表 `overwrite=True` 都不碰它），其他程序怎么用与平台无关。

**「已处理」是真存在库里的状态，不是查询时现算的。** 要点：

1. 详情入库时**直接写同一个文档**的 `is_detail_handled=true` / `detail_status` / `detail_at`，
   不再有「回写列表行状态」这一步；
2. `save_rows` **不用 `index`**（整条覆盖会把详情数据冲掉、把 `created_at` 刷成今天）：
   默认全用 `create`（撞 `_id` 就 409，重复由 ES 挡下）；`overwrite=True` 时用 script
   只替换 `payload_list`（不是 `doc` 合并，否则删掉的键会复活）；
3. 老的 `detail_status = ok/failed/none` + `detail_error` + `sync-detail-status` 已废弃
   （没有按 payload 存在性重建状态的语义了）；旧文档缺 `is_detail_handled` 时按 `false` 处理。

**增量采集**（只采没处理过的）：详情脚本一次只处理**一个** url，批量是外部程序挑 url、逐个调脚本。
挑 url 直接用接口：

```bash
curl 'http://127.0.0.1:$PORT/api/data?code_id=<id>&handled=0&limit=100'
```

- `handled=0` = `is_detail_handled` 为 `false` 或字段缺失（老文档）；`handled=1` = 已处理；
  `detail_status=…` 是状态码精确匹配（如 `ok.` / `ParserError: …` / `ContentError: not configured` / `skip:domain`）；
- 抓失败/要跳过但不写正文：`mark_detail_status('404')` 或 `mark_detail_status('skip:domain')`
  （写 `is_detail_handled=true` + 该状态码 + `detail_at`，按 `PLATFORM_DATA_ID` 定位）；
- 默认详情脚本里请求失败（`is_error`）不 return：模板把 `detail_status` 设为错误哨兵原文后继续
  走默认值 + `save_detail`（占位 content、handled=true、状态码是 `RequestSendError: …` 等）；
- 批量想避免真正发请求：在带 `PLATFORM_DATA_ID` 的详情环境里先调
  `save_detail({'fields': {}}, detail_status='skip:domain')`（会落占位 content + 状态，
  后续 `handled=1` 自动跳过）；`detail_url` 参数只用于日志，不是必需；
- 详情所有写库（`save_detail` / `mark_detail_status`）只要环境变量 `PLATFORM_DATA_ID`
  （从数据行运行 / 批量传 `data_id`），不需要 `PLATFORM_CODE_ID`；缺它直接 `ValueError`，
  不再用 url 反算 `_id`；
- 详情 `fields` 只约定 `content`（列表只管 `title/url/date`）；默认代码解析不到就是占位
  `spiderforge None Content`，配合 `handled=true` + `detail_status='ok.'` 可筛选定位。

### 6.5 列表增量：最大重复翻页数（`save_rows()` 的参数）

翻页采集时，脚本会数「连续几页没有任何新增」，达到上限就停——不用先知道一共多少页。
这个参数**不在配置里**：配置只负责采集，重复判定属于入库，所以它是 `save_rows()` 的形参，
默认 `1`：

```python
save_rows(rows)                  # 默认 repeat=1：连续 1 页没新增就停
save_rows(rows, repeat=3)        # 连续 3 页都没新增才停
save_rows(rows, repeat=-1)       # 不管重复，一直翻到结束页 / 空页
```

| 值 | 行为 |
|---|---|
| `1`（默认） | 有 1 页全是已入库的老数据就停（第 1 页就全重复 → 只采 1 页） |
| `3` | 连续 3 页都没有新增才停（防止中间某页恰好全是老数据） |
| `-1` | 不管重复，一直翻到结束页 / 空页 |

口径和 `get_policy/run_list_online.py` 里的 `if add_ret[0] == 0: break` 一样，
只是把它做成了「连续 N 页」：

```python
        save_rows(page_rows, strict=False, overwrite=False, repeat=1, before_save=globals().get('before_save'))
        if paging_stop():                # 连续几页没新增 → 停止翻页（增量采集）
            break
```

- 计数在 `platform_api` 里（`_PAGING`），`save_rows()` 每调一次更新一次：有新增就清零；
- 达到上限打印「连续 N 页没有新数据，停止翻页（增量采集）」，`paging_stop()` 变 True；
- 它**只在勾选「入库」时存在**（两行都是注入的）；没开入库、或「运行测试」不带配置身份时
  `save_rows()` 返回 `None`，不计数也不误停，会正常翻到底。

### 6.6 入库前的字段校验

`validators.py`（纯函数、不碰网络）在每条数据入库前跑一遍。原则是
**能修的修，修不了的跳过并说清楚原因**——通用采集器不能让一条脏数据毁掉整轮采集：

| 检查 | 处理 |
|---|---|
| 不是字典 | 跳过 |
| `url` 缺失 / 相对地址 / `javascript:` `data:` `mailto:` `file:` 等 | **列表**整条跳过，不兜底（`//host/x` 按 https 补全）；**详情不做 url 校验**（详情只有 content，身份是 `DATA_ID`） |
| `url` 超过 2048 字符 | 跳过 |
| `bytes` 字段 | 按 utf-8 解码（不解码 `json.dumps` 直接抛 TypeError，一条就能让整页失败） |
| `NaN` / `Infinity` | 转成 `null`（否则序列化出非法 JSON，ES 拒收），嵌套结构里也清 |
| `datetime` / `date` / `set` / `tuple` | 转成字符串 / 列表；认不出来的对象 `str()` |
| 整条 `payload` 超过 512 KB | **列表**跳过，并指出最大的几个字段（**不做静默截断**）；详情 `save_detail` 直接抛 `ValueError` |

#### 约定字段按归属分工 + 默认值（2026-12-15）

- **列表**只管：`title` / `url` / `date`（+ `payload_list.date_ts`）——一定出现在 `fields` 里；
  列表**不碰 `content`**（不兜底、不记 `filled`；配了就原样保留）。
- **详情**只管：`content`（`kind='html'` 时清洗，见下）——一定出现在 `fields` 里；
  `title` / `date` / `url` **不补默认、不校验格式**（详情配置里配了就原样保留，不会塞占位值）；
  详情 url 只作 content 相对链接补全的基准（`url_hint`），**不校验、不参与 `_id`、不写进 `fields`**。

以下三种情况会触发兜底（值来自 `config.DEFAULT_*`，改文案改那里，**仅限上面的归属字段**）：

1. CONFIG 的 `fields` 里**没配**这个字段；
2. 配了但**没命中**（XPath / JSON 取不到）；
3. 命中了但**值为空 / 类型不对**——先 `normalize_value()` 再判：`dict` / `list` 转 JSON
   文本后非空就**照用**，不拿默认值盖掉（否则结构化标题白丢）。

| 字段 | 归属 | 规则 | 兜底值 |
|---|---|---|---|
| `title` | 仅列表 | 字符串（超 1000 字截断） | `spiderforge: None Title` |
| `url` | 仅列表 | **绝对 http(s)**，≤2048；取不到就整条跳过（没兜底） | — |
| `date` | 仅列表 | 必须能归一成 `%Y-%m-%d %H:%M:%S`；**晚于当前时间的用入库时间替换**（不计 filled） | `1970-01-01 08:00:00` + `date_ts=0` |
| `content` | 仅详情 | 字符串；`kind='html'` 时删 `display:none` + 补相对链接 + 去 script/input，`text` 原样 | `spiderforge None Content` |

`date` 的解析走 `cs_utils/date_tools.convert_to_standard_time()`：认
`2026-01-02`、`2026/1/2`、`2026.1.2`、`2026年1月2日`（可带时分秒）、ISO（`T…` / 带 `+08:00` / `Z`）、
10 位秒 / 13 位毫秒时间戳；**不认就抛**（`3天前`、`昨天`、没有年份的 `01-02`）→ 填默认值。
不猜年份：猜错会把 2016 年的文章标成 2026。中文日期里 `年/月/日` 两边的空格会先收掉
（`2026 年 11 月 3 日 08:20` 也能解析）。解析出来的时间如果**晚于当前时间**（站点写错年份 / 时区偏差 /
预发布），用当前入库时间代替，`date_ts` 同步按替换后的时间算；这是修正，不算填默认值（不进 `filled`，
不会触发 `strict=True` 整页拒绝）。

**`content` 默认清洗 + 相对链接补全**（2026-12-15，实践三步收进默认）：**前提是 CONFIG 的
`fields` 里 `content` 字段的 `kind` 是 `html`**（`{'name': 'content', 'kind': 'html'}`）；
`kind='text'`（默认的「取文本」）或 `attr` 那些**原样当文本/原值，不跑任何 HTML 清洗**。
详情 `content` 非空且为 html 时按序执行：

1. **删 `display:none` 元素**：`style` 去掉空白转小写后含 `display:none` 的整个元素（含子树）删掉；
2. **补相对链接**：`<a href>` 和 `<img>` / `<video>` / `<iframe>` / `<source>` 的 `src` 用
   `urllib.parse.urljoin(detail_url, 值)` 展开：`/story/2`、`detail.html?id=5`、`../about`、`//cdn.x/a`
   都变绝对地址；`#锚点`、`javascript:` / `mailto:` / `tel:` / `data:` / `blob:` / `about:`、已是绝对
   地址的不动；`detail_url` = `CONFIG['url']`，不是合法 http(s) 就不补；`<link href>`、`<script src>`、
   `data-src` 不在名单不碰；
3. **wash**：删 `<script>…</script>`（含未闭合的残留开标签）和 `<input>`，大小写 / 跨行都算。

前两步 lxml 一次解析、一次 `tostring(pretty_print=True, encoding='unicode')` 输出，再跑第 3 步正则。
**会重排 HTML**：多根片段包一层 `<div>`、纯文本包 `<p>`、换行缩进、`&nbsp;` 变 `\xa0`、属性写法
规范化（libxml2 不认 HTML5 void 标签，`<source>` 会被写成带 `</source>`）。lxml 解析失败（如只有
注释的空壳）退回正则版补链接 + wash，不抛异常。整条管道幂等（尾部 `strip`），
`normalize_row(row, kind='detail')` 与 `prepare()` 共用，所以 editor 右侧测试输出的 content
与 ES 里存的一致。

**`payload_list.date_ts`**：`date` 的 13 位毫秒时间戳（`cs_utils/date_tools.date_to_date_ts()`），
和 `fields` 平级、只列表有。用途是排序 / 范围查询（`fields.date` 是 keyword，本来也能排序，
但数值更好比较）。`date_ts = 0` 就是「没有日期」，前端 / runner 见到 0 当空值处理（显示 `-`、排最后）。
列表默认排序和 `_run_detail.py` 取待处理数据都用这个字段（降序）。
`1970-01-01 08:00:00` 是本机时区的 epoch 0，和 `date_ts=0` 对得上。

**兜底不是静默的**：`prepare()` 返回 `record['filled']`，`save_rows()` 汇总成
`字段不合格已填默认值（本页）：date 3 条`（hook 里 `normalize_row` 填的 `_filled` 也并入）；
`save_detail()` 打 `详情字段已填默认值：content（https://…/story/1024）`（详情只可能填 content）。
测试侧（不跑 save）由生成脚本打印行尾标 `← date 已填默认值` / 详情打
`content 字段不合格，已填默认值`（见 §4.x，`_filled` 是内部键，不写进 ES）。

#### `strict` 的语义（2026-12-14 改）

`strict=True` = **整页先校验完，把所有问题一次抛出来**，此时 `bulk` 还没发生，
所以**这一页一条都不写**。问题包括：

- `before_save()` 抛异常；
- `url` 不合格（整条会被跳过）；
- 任何字段会被填默认值。

```
列表数据不合格 3 条（strict=True，本页未入库）：
  · https://t.com/s1 → 字段不合格（将填默认值）：title、date
  · https://t.com/s2 → 字段不合格（将填默认值）：date
  · https://t.com/s3 → 字段不合格（将填默认值）：date
```

> 列表「入库」默认注入 `strict=False`（能修就修、坏行跳过，整轮继续跑；填默认值会在日志里汇总提示）。
> 调试期确实想「一个坏字段就整页不入」时，把 `compose_ops.py` 里那行改成 `strict=True`；
> 批量 runner `_run_list.py` 同样默认 `--strict false`（旧 `run_list.py` 未维护、仍写死 `strict=True`）。

详情没有「页」的概念：`save_detail(..., strict=True)` 时只要会填默认值就抛，且不入库。

失败的表现（非 strict）：

- **列表**：该条不入库，日志打 `跳过 N 条不合格数据（本页 M 条）：· … → 原因`；
- **详情**：`save_detail` 直接抛 `ValueError`（这条不写库，`is_detail_handled` / `detail_status` 保持原样）；
  要让「失败 / 跳过」也落进状态字段，用 `detail_status=` 参数或先调 `mark_detail_status(...)`。

**详情数据行不存在时**（`sf_data_raw` 里查不到 `PLATFORM_DATA_ID`）直接抛
`ValueError: 数据行不存在（data_id=…）：请先跑列表入库`——不建只有详情的孤儿文档。
（详情模板里解析器抛异常也会兜成空 `fields` 行继续走默认值 + 状态码 + 入库，不会让异常吃掉
`detail_status`；见 `forge_utils._build_main`。）

校验只保证「平台能消费」，不校验业务语义（标题必须像标题、地区合法之类）——
字段是用户自己配的，通用工具不替人做主。

设计取舍：

- **config_list/config_detail 与 code 同存**：代码可当纯文本手改，配置可随时回配置页重新生成，
  两者不强制同步——以 code 为运行事实，config_* 只是「来路」。
- config_* 存成对象是为了**能查**（"哪些配置用 httpx / 抓的是哪个站"），
  但不参与动态映射，见 6.4 那段说明。
- **lists 顶层只有 `code_id` / `code_name` / `payload_list` / `created_at` / `updated_at` /
  `detail_*`（`is_detail_handled` / `detail_status` / `detail_at`）/ `payload_detail` / `meta`**：
  解析出来的字段全在
  `payload_list.fields` 里（`title` / `url` / `date` 映射成 keyword 供检索），
  同层的 `date_ts` 是排序用的 long，`config` 是那次请求的完整配置。
- **入库的刷新粒度**：一页 N 条 → **1 次 `bulk`**（`create` 或 `update`），不是逐条写。
  逐条 `refresh=True` 会让一页 100 条从 0.5s 变成 18s（实测 34 倍差）。

#### 列表内嵌详情 `content_from_list`（2026-12-17）

有些列表接口本身就把详情正文带回来了，不必再跑详情任务。列表行的 `row['fields']` 里如果出现
`content_from_list` 且值是 **dict**，例如：

```python
row['fields']['content_from_list'] = {
    'content': '<div><p>正文…</p><img src="/img/1.png"></div>',
    'other_field': '作者：…',
}
```

`normalize_row(row, kind='list')`（以及 `save_rows` 里对自定义 hook 的兜底）会自动：

1. 把 `content_from_list` 从列表字段摘掉，**不进 `payload_list.fields`**（解析器没命中时字段值是
   `None` 也一并摘掉，按普通列表行处理）；
2. 按详情规则归一 dict 里的所有字段：所有值过 `normalize_value`，`content` 走详情 `_conventions()`
   （空 → `DEFAULT_CONTENT` 占位；config 的 `fields` 里 `content_from_list` 或 `content` 字段
   `kind='html'` 时，按列表行的 `url` 清洗 HTML：删 `display:none` / 补相对链接 / 去 `script,input`）；
3. 同一份文档直接带上 `payload_detail = {'fields': <归一后的详情>, 'config': {}}`，以及
   `is_detail_handled=True`、`detail_status`（content 有效 `ok.`，否则 `ContentError: no valid data`）、
   `detail_at`、`updated_at`（都取列表入库时间）；`payload_list` / `created_at` / `meta` 不变；
4. `overwrite=True` 且该行带详情时，`payload_detail` 与详情状态一起替换（`meta` 仍不动）；
5. 幂等：入库前的 `normalize_row` 与模板打印循环里的第二次 `before_save` 不会重复处理。

### 6.7 请求链路上的「改写」清单

**原则：CONFIG 是请求参数的唯一来源，`build_fetcher()` 只转发。**
`params` 不会被并进 `url`、`data` 不会被改成别的形状、`url` 不会被换成"看起来更完整"的
拼接结果 —— 记录里存下来的就是当时交给 requests 的那份，拿去重放是同一个请求。

下面这些是**全部**例外，每条都写清为什么能接受、能不能看见。

请求前 / 请求时（会影响真正发出去的请求）：

| 位置 | 改了什么 | 为什么 | 看得见吗 |
|---|---|---|---|
| `normalize_config()` | `method` 转大写；缺的 `url` / `headers` / `params` / `cookies` / `data` 补空 | 后面所有代码不用到处判 `None`；大写和 requests 实际发的一致 | 静默 |
| `normalize_config()` | 页面接口传来的 `verify` → `verify_ssl` | 两边历史命名不同，只做单向映射 | 静默 |
| `generate()` | `GET` / `HEAD` 带 `data` → 清空 | 协议上就没有请求体，留着是死配置 | 生成时 `warning` |
| `generate()` | 认不出的 `fetch.lib` / `parse.mode` → 回退 `requests` / `lxml` | 生成的脚本要能跑起来 | 生成时 `warning` |
| `BaseFetcher.set_up()` | 请求头 = `DEFAULT_HEADERS` + `CONFIG.headers` + `cookies` 拼成的 `Cookie` + `fake_useragent` 的 UA | 这三样**只有发请求时才存在**，不写回就查不到真实请求头 | **会回写进 `payload.config.headers`** |
| `BaseFetcher.set_up()` | `method` 大写、`timeout` / `retries` / `delay` 转数字、`verify_ssl` 转 bool | 类型统一（手写 `'15'` 这种字符串也能用） | 静默 |
| `body_kwargs()` | `GET` / `HEAD` 不带请求体；`data` 是字符串就原样发，是 dict 才按 `data_as_json` 走 `json=` / `data=` | 协议约束 + requests 的语义 | 静默 |
| `page_configs()` | 按 `mode` 把页码写进 `url` / `params` / `data`（**只写在每页的副本上**，不回写 CONFIG） | 页码是运行期才确定的，属于"生成这一页的请求" | 部分有 `print` |
| `page_configs()` | `step<=0` → 1、`end<start` → `start`、`count<=0` → 20 | 防呆，避免死循环 / 空跑 | 静默 |

只影响入库的 `payload.config`（不影响请求）：

| 位置 | 改了什么 | 为什么 | 看得见吗 |
|---|---|---|---|
| `full_config()` | 补齐 `DEFAULTS` / `PAGE_DEFAULTS` / `PARSE_DEFAULTS`，字段补上 `kind` / `attr` / `many` / `label` | 单看一条记录能自解释，不用回头对默认值猜哪些是缺省 | 只进 `payload.config` |
| `BaseParser.record` | 剔除 `_` 开头的键（`_page` / `_target`） | 运行时令牌，只服务日志和翻页提示；页码从 `url` / `params` / `data` 里本来就看得出 | 只进 `payload.config` |
| `XPathParser.normalize_field()` | `kind=attr` 但 `expr` 没写 `/@attr` 时补上 | 手写 XPath 最常见的错（`./a/href` 命中 0 个） | 打印改成了什么 |

**已知边界（暂不处理，先说清楚）**：

- `timeout: 0` 会被当成"没填"，回到 15 秒（`or` 的语义）；0 秒超时本身也没实际意义；
- `data_as_json` / `verify_ssl` / `fake_useragent` 如果手写成**字符串** `'false'`，
  会按真值处理（前端传的是真 bool，只有手改 CONFIG 才会踩）；
- 除此之外没有任何地方改写你写的值：要加新的运行时字段，用 `_` 开头即可，
  它不会进库，也不会被当成配置。

**生命周期**：fetcher 提供 `close()`（同步，支持 `with`）与 `aclose()`（异步，支持 `async with`）
释放连接资源——`httpx` 引擎会关闭它的 `Client` / `AsyncClient` 连接池，其它引擎无操作。
生成的脚本在每次请求后立刻显式关闭（列表每页、详情一次、仅采集 / 预览一次）。

**为什么 `headers` 是唯一被写回的**：默认头、Cookie 拼接、随机 UA 都是 fetcher 在发请求时
才补上去的，配置里根本没有这些值。不写回来，库里就只剩"配置里写了什么"，
排查"这个站是不是因为 UA 被拦了"时无从下手。写回来也只是**记录**，不改变请求本身。

---

### 6.8 浏览器渲染引擎 `pwr_render`（2026-12-17）

对接 `browser_pwr_api`（`POST /renderer`，远程 Playwright / Chromium）：请求交给它渲染，
拿回渲染后的 HTML 再走现有解析 / 翻页 / 入库流程，**只替换采集层，模板与解析器不用改**。

| CONFIG 键 | 默认 | 说明 |
|---|---|---|
| `engine` | `requests` | 设为 `pwr_render` 启用 |
| `render_mode` | `0` | 0 pure / 1 stealth / 2 customize / 3 undetected（原样传给 browser_pwr 的 `render_mode`） |
| `pwr_url` | `http://127.0.0.1:3333/renderer` | 渲染服务地址；给 base 地址会自动补 `/renderer`；也可显式写逗号分隔或 **list** 多个地址，每次渲染（含重试）随机选一个（多容器负载均衡请自行在 hook / 自定义代码里设置 `pwr_url`，`forge_core` 不依赖 `cs_utils`） |
| `pwr_code` | `''` | 自定义 Playwright 代码；为空时用内置默认代码 |

- **默认渲染代码**：`new_page.set_default_timeout(timeout*1000)` → `goto(url)` →
  `wait_for_load_state('networkidle')` → `ret_data.append({'html': new_page.content()})`；
  配置里的 `params`（如翻页页码）会并进渲染 URL 的 query；`headers` / `cookies` 会生成
  `set_extra_http_headers` / `context.add_cookies` 注入。
- **自定义 `pwr_code`**：引擎会在代码最前面加一行 `url = '<当前页地址>'`，自定义代码里可直接用
  `url`；结果约定为 `ret_data.append({'html': '...'})`（取第一个带 `html` 键的字典）。
  需要点击、滚动、监听接口、登录态等操作时使用（自定义代码不会自动注入 headers / cookies，需自己处理）；重试 / `delay` / 详情主域校验照常生效。
- **同步引擎**：`pwr_render` 没有异步实现；生成时若传了 `async_mode=True` 会告警并强制按同步生成
  （页面上的同步 / 异步切换在该引擎下隐藏）。默认渲染代码按 GET 打开页面，POST / 请求体请写在
  `pwr_code` 里（生成器会告警）。
- **耗时与超时**：browser_pwr 服务端单次渲染总预算 45 秒；客户端 HTTP 超时取
  `max(timeout + 15, 55)` 秒，让服务端先返回错误。失败统一返回 `RenderError: ...` 哨兵并进入
  `is_error()`，详情会落成 `detail_status: RenderError: ...`。
- **前端**：`/list` 与 `/detail` 的引擎卡片多了一张 `pwr_render`，选中后显示 `renderMode` 下拉；
  `pwr_url` / `pwr_code` 目前不放在可视化表单里，需要时在生成后的 `CONFIG` 里改（完整配置会写出）。

### 6.9 可选反爬工具 `cs_utils/spider_tools.py`（默认不调用）

对接 `spider_api` 容器（`http://127.0.0.1:7777`，仅内网访问）和
`browser_pwr_api` 容器（`http://127.0.0.1:3333`，仅内网访问），把里面的接口封成普通函数
放在 `cs_utils/` 下。**和项目默认流程没关系**：项目本体不 import、采集/入库默认都不会调用，
只在你自己写的 `before_save` / 生成脚本 / 自定义 fetcher 代码里按需使用：

```python
from cs_utils.spider_tools import exec_js, encrypt_or_decrypt, verify_code, slide_match
from cs_utils.spider_tools import renderer, code_proxy_requests

sign = exec_js(js_code, 'get("abc")')                        # 执行 JS
token = encrypt_or_decrypt(1, 'abc', key=k, iv=v)            # 加解密：1=AES 2=DES 3=RSA 4=SM3 5=SM4 6=SM2 7=EMJ
text = verify_code(img_bytes)                                # 字符验证码识别（bytes 自动 base64；URL 自动 type=1）
info = slide_match(block_bytes, canvas_bytes)                # 滑块识别 -> dict

# browser_pwr_api /renderer：执行 Playwright 操作代码，返回接口的 result（通常是 ret_data 列表）
out = renderer("url = 'https://example.com/login'\n"
               "new_page.goto(url)\n"
               "new_page.wait_for_load_state('networkidle')\n"
               "ret_data.append({'html': new_page.content()})",
               marked='demo', render_mode=0)

# browser_pwr_api /code_proxy_requests：代发 requests 请求（GET/POST）
resp = code_proxy_requests('https://example.com/list', request_type=1,
                           headers={'User-Agent': '...'}, params={'page': 1}, cookies={'k': 'v'})
print(resp['status_code'], resp['result'])                   # result 为响应体（str 或 dict）
```

- 默认地址：`SF_SPIDER_API_URL`（默认 `http://127.0.0.1:7777`）、
  `SF_PWR_API_URL`（默认 `http://127.0.0.1:3333`）；两者都支持**逗号分隔多个地址**
  （如 `SF_PWR_API_URL=http://a:3333,http://b:3333`），多容器部署时每次调用随机选一个；
  在 spiderforge 容器里也能访问（compose 已透传 `SF_PWR_API_URL` / `SF_SPIDER_API_URL`，在 `.env` 里配即可）；
- `pick_base_url(urls)`：从任意地址列表里随机挑一个（只有一个就直接返回它；空列表抛 `ValueError`）。
  `exec_js` 等 `spider_api` 接口用 `BASE_URLS`、`renderer` / `code_proxy_requests` 用 `PWR_BASE_URLS` 都走它；
  `pwr_render` 引擎不会自动调用，想在采集引擎侧做多容器负载均衡时，可在自定义 hook / 生成代码里
  调用它（如 `pick_base_url(PWR_BASE_URLS)`）把结果写进 `CONFIG['pwr_url']`；
- `renderer(code, marked='', render_mode=0)`：`render_mode` 0=pure / 1=stealth / 2=customize /
  3=undetected；`result` 是 `'__error_result__'` 或 `None` 时抛 `RuntimeError`（带接口 msg）；
- `code_proxy_requests(...)`：`request_type` 1=GET / 2=POST，`headers` / `cookies` / `params` /
  `data` 都传 dict；`post_to_json=True` 时 `data` 转 JSON（默认表单）；`time_out`（≤77 秒）是
  服务端单次请求超时，`max_retry_count`（≤5）是失败重试次数；返回
  `{'status_code', 'result', 'msg', 'request_count'}`，`result` 为 `'__error_result__'` 时抛
  `RuntimeError`；4xx/5xx 也算“有响应”不抛错，自己看 `status_code`；
- 函数都接受 `base_url` / `timeout` 参数；失败统一抛 `RuntimeError`（带接口返回的 `msg`），
  需要容错自己 `try/except`；
- 这些接口目前**无鉴权、仅内网访问**，后续需要再给服务加 token。

## 7. 部署

### 7.1 本地（Windows，当前方式）

```bash
# 在 spider-forge 根目录（也就是 .venv 所在的那一级）执行；
# 任意 cwd 都行 —— run.py 自己会加 sys.path
.venv/Scripts/python.exe spiderforge/run.py
```

### 7.2 容器部署（推荐）

**分工**：镜像仓库只放**环境镜像**（Python + 依赖，不含任何业务代码）；
代码永远在部署机上本地构建。这样仓库里不会有你的代码，也不会有密钥。

```
registry.cn-hangzhou.aliyuncs.com/rice_utils/spider_forge:v1.0
  ├─ Python 3.13 + requirements.txt 全部依赖
  ├─ tzdata + procps/net-tools/curl/iputils-ping
  ├─ ENV TZ=Asia/Shanghai / PYTHONUNBUFFERED=1 / PYTHONDONTWRITEBYTECODE=1
  └─ 不含：项目代码、config.py、jobs/、任何密钥
```

环境镜像 `registry.cn-hangzhou.aliyuncs.com/rice_utils/spider_forge:v1.0` 已推到 ACR（不含项目代码，约 353MB / 压缩 85MB）；应用镜像由 compose 的 `dockerfile_inline` 本地构建。

#### 步骤

**1. 准备环境变量**

```bash
cp .env.example .env
```

`.env` 里必填两个：

| 变量 | 说明 |
|---|---|
| `SF_AUTH_KEY` | 登录密钥。生成一个：`python -c "import secrets;print(secrets.token_urlsafe(24))"` |
| `PLATFORM_ES_KEY` | ES 的 ApiKey |

其余有默认值，按需改（见下方「部署开关」）。

**2. 构建 + 启动**

```bash
docker compose up -d --build
```

compose 会用 `dockerfile_inline` 把 `spiderforge/` 的代码和仓库根的 `README.md` / `DETAIL.md` 叠到环境镜像上（build context 是仓库根），产物是本地镜像 `spiderforge:local`。

**3. 验证**

```bash
docker compose ps                       # STATUS 应为 Up (healthy)
curl -H "X-Auth-Key: $SF_AUTH_KEY" http://127.0.0.1:5555/api/meta
```

浏览器打开 `http://127.0.0.1:5555` → 跳登录页 → 输密钥。

#### 部署开关

| 环境变量 | 默认 | 说明 |
|---|---|---|
| `SF_PUBLISH_PORT` | `5555` | 宿主侧端口。和本机已占用端口冲突时改它 |
| `SF_COOKIE_SECURE` | `0` | HTTPS 后面设 `1`（cookie 加 Secure）。http 下设了浏览器会丢 cookie |
| `SF_TRUST_PROXY` | `0` | 在 cloudflared / nginx 后面设 `1`，否则所有访客都是同一个 IP |
| `SF_TRUST_PROXY_FROM` | `127.0.0.1/32,::1/128` | 只信任来自这些网段的转发头。**应用跑在容器里时必须加 `172.16.0.0/12`**，原因见下面「放在 Cloudflare Tunnel 后面」 |
| `SF_HEALTH_POLL` | Windows 开 / Linux 关 | 前端要不要定时轮询 `/api/health` |
| `PLATFORM_ES_URL` | `https://host.docker.internal:9200` | 容器里 `127.0.0.1` 是容器自己，ES 在宿主上就用这个 |

#### 放在 Cloudflare Tunnel 后面

**必须加可信网段**，否则 `TRUST_PROXY` 形同虚设：

```
SF_TRUST_PROXY=1
SF_TRUST_PROXY_FROM=127.0.0.1/32,::1/128,172.16.0.0/12
```

原因：cloudflared 连的虽然是 `127.0.0.1:5555`，但应用容器在 bridge 网络里，
Docker 的端口转发会把**源地址改写成网桥网关**（实测是 `172.18.0.1`）。
这个地址不在默认可信网段里，转发头就会被当成伪造而忽略——会话表里记录的
`ip` 全是 `172.18.0.1`，登录限速也会退化成全局限速。

`172.16.0.0/12` 覆盖所有 docker 默认网段，只对自己的容器/宿主开放，
外部流量不可能以这个源地址出现。



cloudflared 在本机连 `http://127.0.0.1:5555`，TCP 源地址也是回环。不设 `SF_TRUST_PROXY=1` 的话：

- **登录限速退化成全局限速** —— 一个陌生人连错 5 次能把所有人锁 5 分钟
- 会话表里的 `ip` 字段全是同一个地址，等于没用

所以要同时设这三个：`SF_COOKIE_SECURE=1`、`SF_TRUST_PROXY=1`、`SF_TRUST_PROXY_FROM`（按 cloudflared 实际来源补网段）。

#### 常见问题

| 现象 | 原因 |
|---|---|
| `required variable SF_AUTH_KEY is missing a value` | 没建 `.env`，或 `docker compose` 不在项目根目录执行 |
| 页面能开但 ES 报「认证失败」 | `PLATFORM_ES_KEY` 不对，或 ES 没起 |
| 容器一直 `unhealthy` | healthcheck 打的是 `/api/meta`（要登录），密钥错了就 200 不了；`docker inspect` 看 `State.Health` |
| 端口被占用 | 宿主 5555 被占，`.env` 里改 `SF_PUBLISH_PORT` |
| 「停止」按钮没反应 | 旧镜像的问题。`proc.kill_tree` 的 Linux 分支已加（`killpg` 整组）；确认镜像不是很久以前的 |

#### 容器里不能做的事

- **不要挂 `/var/run/docker.sock`** —— 等于把宿主 root 送出去
- **不要 `privileged: true`** —— 关掉所有隔离
- **不要挂宿主大目录**（如整个项目目录、家目录）—— 容器能改你磁盘上任何东西
- `jobs/` 用 named volume（compose 已配），不要绑 NTFS 目录

#### 仍然只支持单副本

会话表、登录限速表、`MAX_CONCURRENCY` 并发槽都在进程内存里。多副本会导致：
登录落在 A、请求路由到 B 就 401；限速被绕过；实际并发变成 N×3。

### 7.3 Linux 原生（不用容器）

```bash
python3.13 -m venv .venv && .venv/bin/pip install -r requirements.txt
SF_AUTH_KEY=xxx PLATFORM_ES_KEY=xxx .venv/bin/python run.py
```

需要自己保证：时区（`TZ=Asia/Shanghai`）、`jobs/` 目录可写、进程守护（systemd 或 supervisor）。

---

## 8. 注意事项

**安全**

1. 不是沙箱：采集代码以 worker 权限执行，能读写文件、连内网、发外网请求。
2. `/api/run/test` 可执行任意代码、`POST /api/codes` 可写入任意代码，**只适合本地/内网**；
   对外必须加鉴权（网关注、或照着 `config.py` 加 API Key 校验）。
3. ES ApiKey 写在 `config.py` 默认值里，换机器要改（或设 `PLATFORM_ES_KEY`）。

**执行语义**

4. 每次运行一个全新子进程：变量、import 状态都不跨请求。
5. `stdin` 只用来传 spec（读完即关），代码里 `input()` 会 `EOFError`。
6. `__file__` 是虚拟路径：`dirname` 可用，`open(__file__)` 会失败。
7. 停 = 进程被杀：已解析未入库的数据不保留，续跑只能重新提交（入库按页做，所以已入库的页不受影响）。

**行为**

8. 翻页遇到空页会 `break`，不算异常（`status=done`，`item_count` 是实际条数）。
9. `compose` 找不到锚点会 400 —— 手改代码时别把 `'*******import*******'` / `'*******save*******'` 删了。
10. 预览和运行都会走真实网络：默认 `delay=0.1s`（先跑得快），对正式站点批量采集前记得调大。
11. 翻页默认只翻 **5 页**（`page.end=5`，遇到空页会提前停）；要全量采集时在配置里调大。
12. 翻页还会「遇到重复就停」：`save_rows()` 的 `repeat` 默认 1，连续 1 页没有新增就收工
    （增量采集）。想不管重复、按 `end` 翻到底，在生成的代码里写成 `save_rows(page_rows, repeat=-1)`。

---

## 9. 排错

| 现象 | 原因 | 处理 |
|---|---|---|
| 启动日志 `连不上 Elasticsearch` | ES 没起 / 端口不对 | 启动 ES，检查 `PLATFORM_ES_URL` |
| `429 并发已达上限 3` | 同时跑的采集到了 `MAX_CONCURRENCY` | 等前一个结束；异常中断槽位会自动释放 |
| `400 未找到 <var> = list(build_parser...` | 代码被手改丢了锚点 | 恢复锚点行，或从配置页重新生成 |
| `400 请提供名称` / `名称只能用中文…` | 名称为空，或带空格 / 斜杠 / 问号等特殊字符 | 按规则改名称（它是主键，也是 _id 的来源） |
| `400 名称是唯一标识，不能直接改` | 想用 PUT 改名称 | 用新名称 `POST` 一份，再 `DELETE` 旧的 |
| `400 该任务没有这份代码` | `code` 传空且库里 `code_list`/`code_detail` 也是空 | 先在编辑页保存一次 |
| 运行后 `item_count=0` 但日志有数据 | 没勾「入库」，或勾了但 `url` 字段为空 | 勾选入库；确认字段里有 `url` |
| 标题/链接全是 `-`，日志首行提示「这些字段没取到值」 | `expr` 把属性当子元素写了（`./a[1]/href`） | 运行时会自动改成 `./a[1]/@href` 并打日志；重跑即可，也可以手写规范形式 |
| 日志里的标题以 `…` 结尾 | 旧版显示层按 46 字截断（**入库的 title 一直是完整的**） | 已放宽到 400 字，日志里看到的就是完整标题 |
| 链接变成「站点地址 + 标题」 | `kind=attr` 但 expr 只写到元素（`./a[1]`），运行时取到的是文字 | 同上，会自动补 `/@href`；规范写法是 `./a[1]/@href` |
| 日志「入库 6 条（新增 0、已存在跳过 6）」 | 这页数据之前采过，`_id` 相同，被 ES 的 409 挡下了 | 正常现象；要刷新内容传 `overwrite=True` |
| 只跑了 1 页就停 | `repeat` 默认 1，第 1 页全是老数据 | 想按 `end` 翻到底：`save_rows(page_rows, repeat=-1)` |
| 数据行「已处理 / 未处理」不对 | 处理状态是存库的，可能被手动改过 | `POST /api/data/{id}/detail-status` 手动改/重置（`is_detail_handled:false` 清回未处理） |
| 单页入库很慢（几十秒） | 退回成逐条 `refresh=True` 了 | 确认 `platform_api.save_rows` 里是一次统一 refresh |
| 本地示例站 502 | 系统代理拦了 127.0.0.1 | 已有 `NO_PROXY` 兜底；检查 `child_env()` |
| 中文乱码 | 客户端按非 UTF-8 解码 | 服务强制 UTF-8，客户端按 utf-8 解析 |
| 启动后页面空白 | 静态目录没挂上 | 确认 `STATIC_DIR` 指到 `spiderforge/static` |
| 运行卡住、超时且**一行输出都没有** | 子进程压根没跑起来：机器正忙（ES/Kibana 刚启动那几分钟）、venv 里的 .pyd 被 Defender 扫得很慢 | 等 1-2 分钟再跑；把 `D:\es\*` 加进 Defender 排除项；报错文案会明确写「子进程一点输出都没有」 |
| 运行卡住但有输出 | 代码本身慢（请求超时、`delay` 太大、死循环） | 调大超时或改代码；看日志最后一行停在哪 |

---

## 10. 已知问题 / 后续可做

2026-12-22 逐条复核后，当前**没有已知的待改问题**。下表只保留此前复查中发现、并已修掉的几项作为记录：

| 优先级 | 位置 | 问题 | 建议 |
|---|---|---|---|
| ~~高~~ | ~~`forge_core/fetchers.py` + `forge/forge_utils.py`~~ | ~~httpx 引擎**每页/每 URL 建一个 Client 且不 close**，连接池泄漏（requests 引擎无此问题，所以日常没暴露）~~ → **已修（2026-12-22）**：fetcher 新增 `close()` / async `aclose()`（httpx 关闭连接池，其它引擎无操作）并支持上下文管理；生成模板每次请求后显式关闭（列表每页、详情/仅采集/预览各一处） | — |
| ~~高~~ | ~~`exec/exec_compose_cst.py`~~ | ~~注入是 CST 级的，锚点靠两行标记：标记被删掉就插不进去，缺 compile 自检~~ → **已修**：注入后 `_check_compiles()` 编译自检，失败 400 并指出行号；锚点缺失由 CstComposer strict 直接报错（2026-12-20 复核） | — |
| ~~高~~ | ~~`store/store_utils.py`~~ | ~~`ensure_indices` 无条件 `put_mapping`，冲突被吞~~ → **已修（2026-12-08）**：改成逐字段 `put_mapping`，一个字段冲突不再拖垮整份（当时就是它让 `config_detail` 没加上） | — |
| ~~中~~ | ~~`run.py`~~ | ~~没有兜底 `Exception` handler~~ → **已修**：`unhandled_exception_handler` 会回带类型/位置/traceback 尾部的 JSON；分页参数由 `paging.py` 统一校验成 400 | — |
| ~~低~~ | ~~`forge/forge_utils.py`~~ | ~~生成时间写进代码 → 同一配置两次生成文本不同，无法 diff~~ → **已修（2026-12-10）**：`comments=False`（默认）把模块 docstring 一并删掉，同一配置两次生成字节一致 | — |

另外两处**设计取向**（不算 bug，但要知道）：

- 前端 `list.js` 是全局脚本（`$`、`esc`、`state` 都在 window 上），`detail.js`/`editor.js`
  是 IIFE。后续再加脚本建议统一包 IIFE，免得撞名。
