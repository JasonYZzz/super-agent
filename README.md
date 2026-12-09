# Super Agent Harness

Super Agent Harness 基于 AgentScope 2.0.13，提供 Python API 和 Web 聊天界面。它复用原生会话、工具权限、审批和 SSE，并提供工作区、Skill 与 MCP 管理、可跨轮继续的任务和文件交付。随仓库提供可离线运行的工单示例。

[本地启动](#在本机运行) · [Web UI](#本地-web-ui) · [通用助手 API](#通用助手-api) · [部署](deploy/README.md) · [设计与验收](#设计与验收) · [贡献指南](AGENTS.md)

## 在本机运行

后端需要 uv 和 Python 3.11。启动 Web UI 还需要 Node.js 24 和 pnpm。第一次同步从 PyPI 获取依赖，离线验收使用本地确定性模型、本地工单库和回环 HTTP。

```bash
uv sync --frozen --python 3.11
uv run --frozen python -m super_agent.demo
```

验收程序从一个新目录启动服务，创建 Agent、模型凭据和 Session。它通过真实 HTTP 提交任务，订阅原生审批事件，在重启后确认发布，下载并校验报告。随后它用另一个目录恢复停服快照，再通过原会话下载同一产物。命令输出数据目录，内含 `acceptance.json`、`report.md`、服务日志和恢复副本。每次运行使用独立数据，不覆盖之前的结果。

手工测试工单示例时，先准备示例 Agent 和工单。使用内置通用助手可直接进入标准聊天。下列命令会打印一条带绝对数据目录的启动命令，以及可直接用于 API 的两个 ID。

```bash
uv run --frozen python -m super_agent.demo --prepare --output .runtime/local
```

常规服务默认隐藏离线验收模型和旧数据目录中的验收凭证。使用验收命令输出的专用启动入口可继续运行离线示例。也可以从空数据目录启动。服务默认使用 `.runtime/service.sqlite3` 与 `.runtime/workspaces`，仅接受回环连接上的本机身份。

```bash
uv run --frozen uvicorn super_agent.app:build_app --factory --host 127.0.0.1 --port 8000 --no-proxy-headers --no-access-log
```

打开 [API 文档](http://127.0.0.1:8000/docs)。在准备好的会话上，使用以下消息发起一次运行。

```json
{
  "agent_id": "<session.json 中的 agent_id>",
  "session_id": "<session.json 中的 session_id>",
  "input": {
    "role": "user",
    "name": "operator",
    "content": [{"type": "text", "text": "核对 DEMO-1，生成报告"}]
  }
}
```

| 操作 | HTTP 入口与约定 |
|---|---|
| 提交 | `POST /chat/` 返回 `queued` 与 `queue_item_id` |
| 观察与恢复 | `GET /sessions/{session_id}/stream?agent_id=…` 订阅 SSE；重新连接前使用同一会话的 `/messages` 读取历史和游标 |
| 确认或拒绝 | 收到 `REQUIRE_USER_CONFIRM` 后，以相同 ID 再次 `POST /chat/`。将 input 设为 `{"type":"USER_CONFIRM_RESULT","reply_id":"原值","confirm_results":[{"confirmed":true,"tool_call":原始调用对象}]}`；拒绝时传 false |
| 中断 | `POST /sessions/{session_id}/interrupt?agent_id=…` |
| 读取结果 | `GET /workspace/directories` 带 agent_id、session_id、path=artifacts/会话ID、exports_only=true。按回执所给路径调用 `POST /workspace/files/download-token`，随后 `GET /workspace/files` 携带这三个参数与 token |
| 配置客户端 | 服务保留原生路由和请求形状。项目的 `web_ui/` 基于官方 2.0.12 的完整示例副本，并按服务公开的能力呈现会话控件。跨端口访问时将界面的实际 origin 写入 `HARNESS_ALLOWED_ORIGINS`。使用 OIDC 时，客户端的 API 与 SSE 请求均应发送 Bearer token |

确定性模型专用于核对示例工单。实际模型可以通过原生 `/credential/` 创建提供方凭据，并在 Session 的 `chat_model_config` 中选择对应模型。生产进程仅注册实际模型提供方。

## 工单核查团队

在启动服务的环境中设置 `HARNESS_TEAM_RUNS=true` 和 `HARNESS_CORE_RUNS=true`。打开通用助手并选择聊天模型，在“显示高级设置 → 聊天面板”中开启“持续执行与交付验收”和“工单核查团队（CSV）”。上传[示例工单](examples/ticket-review.csv)，输入“核对本批工单并列出异常”。

CSV 使用 UTF-8，可带 BOM，表头为 `ticket_id,expected,actual,evidence`，也可使用“工单号、应付金额、实付金额、凭据”。每批 1–100 条、最大 64 KiB，金额最多两位小数。证据助理核对原文，核算助理复算实付减应付。任务卡显示成员状态和用量，关闭页面后仍会执行。重新打开原会话即可查看草稿、批准发布并下载 Markdown 报告。发送替换 CSV 可修订当前委托，单独重试按钮只重新运行失败成员。

在智能体的创建或编辑窗口可选 20 款本地头像。主助理、证据助理和核算助理的默认头像依次为柴犬、猫头鹰、松鼠。实现选型、恢复测试与离线对照数据见[团队实施记录](docs/multi-agent-implementation-plan.md#实施记录)。

## 通用助手 API

网页启用「持续执行与交付验收」时，通过 `POST /assistant/messages` 发送消息。先用 `POST /assistant` 获取 `session_id`（无需请求体），或使用现有的通用助手会话。选用已装配的 Skill 时，将 `Skill to use: "技能名称"` 独占一行写入 `text`，其余行是材料和要求。下面使用仓库自带的 `evidence-analysis`。

```json
{
  "session_id": "<通用助手 session_id>",
  "request_id": "evidence-001",
  "text": "Skill to use: \"evidence-analysis\"\n请区分以下材料的事实和未知项：周一发出 12 件，周二确认签收 10 件，其余签收情况未记录。"
}
```

| 操作 | HTTP 入口与约定 |
|---|---|
| 发送新消息 | `POST /assistant/messages`。每条新消息使用新的 `request_id`，网络重试沿用原编号和请求体 |
| 发送附件 | 先用 `POST /run-inputs` 上传 `multipart/form-data` 的 `file`，再传 `attachments: [{"asset":"<返回的 asset>","filename":"<返回的 filename>"}]` |
| 补充活动任务 | 向 `POST /assistant/messages` 发送新消息，并将 `reply_to` 设为原任务的 `id` |
| 直接创建任务 | `POST /runs` 接受 `goal`、`request_id`、可选的 `session_id` 和 `skill_refs: ["evidence-analysis"]`。会话消息接口通过 `text` 指定 Skill |
| 查询结果 | `202` 返回任务视图。检查 `skill_versions` 中是否包含所选 Skill，再用响应 `id` 查询 `GET /runs/{id}`。技能固定失败时，任务可直接进入 `failed`，原因见 `detail` |

[Swagger 的通用助手消息接口](http://127.0.0.1:8000/docs#/tasks/message_assistant_messages_post) · [OpenAPI JSON](http://127.0.0.1:8000/openapi.json)

## 跨会话记忆

使用支持工具调用的聊天模型，在对话里输入「请记住，以后的工单报告先给差异表」。按当前会话的权限模式批准保存后，用同一账号为同一个 Agent 新建会话，询问「我偏好的报告格式是什么？」。也可以要求「列出我的记忆」「把报告偏好改为先给摘要」或「忘记报告格式偏好」。内置离线 demo 模型用于工单和通用助手的确定性验收，偏好记忆请用支持相应工具调用的业务模型测试。

服务为每轮对话装配原生 `AgenticMemoryMiddleware`。它在系统提示中提供简短的主题索引，模型通过 `list_memories`、`read_memory`、`save_memory`、`forget_memory` 操作笔记。写操作遵循会话工具权限，修改与删除校验最近读到的修订号。SQLite 或 PostgreSQL 按经验证的用户和 Agent ID 保存主题，索引从同一份记录生成。删除 Agent 时数据库级联清理其笔记。遗忘处理当前笔记，已保存的历史对话遵循会话自己的保留策略。

在 Web 聊天页打开右上角的「聊天面板 → 长期记忆」即可查看、新建、编辑或删除当前用户与当前智能体的记忆。编辑和删除基于打开笔记时的修订号。

## 本地 Web UI

聊天模型列表按 DashScope 凭证配置的官方 Base URL 读取 `/models`，可发现新上线的聊天模型。目录不可用时回退到 AgentScope 随包模型卡。

使用 `demo --prepare` 输出的启动命令可以直接打开本地知识库目录并连接本地界面。自行启动本地 API 时设置 `HARNESS_ALLOWED_ORIGINS='["http://127.0.0.1:5173"]'`。在另一个终端执行 `./scripts/start_web_ui.sh`，然后打开 [本地 Web UI](http://127.0.0.1:5173)。在连接页填写服务地址 `http://127.0.0.1:8000` 和本地显示名 `operator`。准备过示例数据后，可在 Agent 列表打开“工单核对助手 v1”。

在默认的「对话」视图，点击输入框底部的加号，选择「会话工具」即可展开工具栏，设置工作目录或打开「工作区报告」下载已发布的文件。「工作台」视图直接显示这组工具。从聊天消息打开支持预览的文件时，宽屏下可在右侧查看文档并继续对话。从报告弹窗打开预览时，关闭预览即可回到报告列表。

文字对话进行中，点击输入框底部加号旁的权限模式即可切换。服务在下一次工具权限检查时读取新模式。已经开始的工具继续执行，已弹出的审批仍需单独处理。

在聊天输入框键入 `@` 可浏览并引用工作区中的文件或文件夹。输入 `/` 可选当前工作区的技能、个人技能库中的技能、插件工具、已连接的 MCP 工具和已启用的浏览器工具。选择技能库中的技能时，先加入当前工作区，确认可用后再添加到草稿。也可从输入框加号菜单选择「引用工作区文件」或「技能与工具」。选中的项目随消息交给 Agent，模型仍按会话权限调用工具。也可通过聊天面板从个人库添加技能或 MCP。

前端直接向 Python 服务发送聊天请求。目录结构、构建命令与代码检查见[前端开发指南](web_ui/frontend/README.md)。

浏览器回归需要先启动本项目的 Web UI。下面的命令会创建临时数据和独立 API 进程，自动在 Chromium 中连接、发送消息、同意发布、刷新读取历史，并使用浏览器请求校验下载摘要。它会保存审批和完成状态的截图。可通过 `CHROME_BIN` 指定现有 Chrome 可执行文件，或使用 Playwright 安装的 Chromium。

```bash
uv run --with playwright==1.58.0 playwright install chromium
uv run --frozen --extra local-rag --with playwright==1.58.0 python scripts/verify_web_ui.py
```

## 服务和扩展

| 职责 | 落点 |
|---|---|
| 服务装配 | `app.py` 将官方服务、SQL 记录库、总线、工作区和按会话创建的中间件组合在同一生命周期中 |
| 工作区 | `workspaces.py` 使用原生 Local、Docker 或 K8s manager 分配 ID，按原生作用域发现工具、Skill 与 MCP，供原生 Agent 卸载压缩上下文和长工具结果。扩展核对 SQL 绑定与卷上的随机标记 |
| 资源中心 | 默认注册 GitHub MCP Registry 与 ClawHub。安装进入用户资源池，再从会话面板装配到工作区；「MCP 中心 → 已安装的 MCP」支持粘贴或选择 mcpServers JSON 批量导入，重名时整批回滚。Hub 安装的 MCP 支持按卡片轮换密钥。「技能中心 → 我的技能库」支持导入单个 SKILL.md、技能文件夹或 ZIP，可在其他工作区复用。每包最多 1,000 个文件、共 8 MiB，ZIP 按解压后的文件总量计算，SKILL.md 须位于压缩包根目录或单层技能文件夹内。聊天面板也支持直接配置 MCP、上传工作区技能。`build_app` 的 `mcp_hubs` / `skill_hubs` 参数可注入自定义中心 |
| 工具 | `plugins.py` 提供 lookup_ticket、update_ticket、publish_report。读取校验 owner；写工具遵循原生权限模式与规则，工单更新按期望修订号提交，同一会话重试返回同一操作回执 |
| 产物 | 写入前计算摘要，经 Workspace backend 写入并回读核验，最后提交 SQL 回执。下载限定该 owner 和会话已提交的文件，60 秒签名绑定 owner、Agent、会话和路径，下载时再次校验大小与摘要 |
| 身份与共享 | `identity.py` 验证 JWT 的 RS256 签名、issuer、audience、有效期、subject 和租户 claim。`boundary.py` 用验证后的 owner 替换外部身份头。共享策略读取运营方维护的资源引用，示例见 `config/grants.example.json` |
| 版本与预算 | `templates/ticket-agent.v1.json` 为可发布的 Agent 配置。新版本创建独立 Agent ID，旧会话保留原 ID。`budget.py` 在每次模型调用前按加权 token 检查预算，缓存读取按折扣计入，用尽后只保留完成工具；运行日志包含模型用量、审批决定、回执及关联 ID |
| 数据 | 框架管理会话、消息、权限状态与任务。扩展表保存工作区标记、工单、更新回执、报告索引与记忆主题。生产迁移入口为 `python -m super_agent.migrate` |

增加业务模块时，在 `app.py` 的会话中间件工厂注册新的 `MiddlewareBase`，由 `list_tools()` 返回带输入 schema 的 FunctionTool。工单例子展示了怎么把已经验证的 owner 和绑定工作区传给工具。操作工作区文件使用 `workspace.get_backend()`。对外部工单系统集成时，把本地修订号和回执契约映射到业务系统的幂等接口。

## 配置

所有设置通过 `HARNESS_` 环境变量注入。列表型设置使用 JSON 数组。

| 设置 | 作用 |
|---|---|
| ENVIRONMENT、DATA_DIR | local / production；开发数据目录默认 .runtime |
| DATABASE_URL、REDIS_URL | 本地默认 SQLite 与进程内总线。生产使用 postgresql+asyncpg 连接和 Redis 连接，API 副本共享两者 |
| WORKSPACE、WORKSPACE_DIR、WORKSPACE_TTL | local / docker / k8s；本地与 Docker 根目录；实例缓存 TTL 默认 3600 秒。本地 PER_AGENT 的物理目录为 basedir/agent_id，用于可信单人开发 |
| SANDBOX_NAMESPACE、SANDBOX_SERVICE_ACCOUNT、SANDBOX_IMAGE、SANDBOX_STORAGE_CLASS、SANDBOX_STORAGE_SIZE | K8s 工作区的命名空间、低权限账户、镜像、PVC 类型与容量。Docker 和 K8s 使用 PER_SESSION；K8s 关闭缓存实例时保留 PVC |
| OIDC_ISSUER、OIDC_AUDIENCE、OIDC_JWKS_URL、TENANT_CLAIM | 由部署方固定；默认租户字段 tid。身份按 issuer、tenant 和 subject 映射。管理连接器、凭据和调度配置需要 harness.admin scope |
| DOWNLOAD_SECRET、ALLOWED_ORIGINS、GRANTS_FILE | 生产副本共享签名密钥（至少 32 字符）；明确客户端来源；共享文件按 owner ID 授予 read 或 edit，更新文件后下次请求生效 |
| MCP_HUB、MCP_HUB_BASE_URL、MCP_HUB_TOKEN | 默认启用 GitHub MCP Registry；可切换内部兼容镜像并配置可选访问令牌 |
| SKILL_HUB、SKILL_HUB_BASE_URL、SKILL_HUB_TOKEN、HUB_TIMEOUT | 默认启用 ClawHub；可切换内部兼容镜像、配置可选令牌和中心请求超时 |
| MCP_URL、TOKEN_BUDGET、TRACE | 默认 MCP 服务地址，按工作区作用域装配；TOKEN_BUDGET 是单次回复的加权 token 上限，默认 1000000，只用于拦住失控的回复；TRACE 启用原生 TracingMiddleware，导出还需要进程配置 OpenTelemetry SDK provider 与 Collector |
| AGENTIC_MEMORY | 默认 true，启用当前用户和 Agent 专属的跨会话记忆 |
| MEMORY_ASYNC_RETRIEVAL | 默认 false。设为 true 后，原生中间件额外使用当前聊天模型在后台选择相关主题，在推理检查点注入正文 |
| LOCAL_RAG | 供单进程本机 Web UI 使用。以 `--extra local-rag` 安装依赖并设为 true 后，装配原生 CollectionPerKbManager、本地持久化 Qdrant、BlobStore 与索引 worker。文档向量化需要选择已配置的 embedding 模型 |
| SESSION_PERMISSION_MODES | 会话菜单与会话写接口共用的模式列表，默认开放 AgentScope 的全部五种模式，须包含 `default`。服务通过 `GET /openapi.json` 的 `x-harness` 提供这些设置 |
| SCHEDULER | 默认关闭。需要 Cron 时，在共享后端且仅有一个调度所有者的部署中开启 |

本地 SQLite 持久化会话与业务回执，进程内总线上的队列和暂存事件随进程退出而释放。已持久化的待批会话可跨进程恢复。跨副本使用 RedisMessageBus。会话删除后，已签发的下载链接也会被拒绝；示例保留已发布文件与 SQL 回执，以便按企业归档期限统一处理。

## 设计与验收

| 目录 | 内容 |
|---|---|
| `src/super_agent/` | Python API、运行编排、工作区、身份和内置技能 |
| `web_ui/` | 基于 AgentScope 示例修改的 Web UI、前后端构建配置及锁文件 |
| `tests/`、`scripts/` | 集成测试、离线验收和本地 Web 启动脚本 |
| `docs/`、`deploy/` | 技术与验收文档、Docker 和 Kubernetes 部署样例 |

本地数据库、会话工作区、上传文件和本机安装的 Skill 保存在运行数据目录（默认 `.runtime/`）。在新环境可按需通过「技能中心 → 我的技能库」重新导入 Skill。凭据通过环境变量或服务的凭据接口配置，仓库提供 [共享规则样例](config/grants.example.json)。

```bash
uv run --frozen pytest -q
uv run --frozen python scripts/measure_workspace.py
uv run --frozen ruff check src tests scripts
uv build --wheel
```

本地基线覆盖跨副本审批、拒绝与中断、租户同名主体的归属、权限撤回、预算收尾、真实 stdio MCP 调用、Skill 播种、会话卸载、缺卷恢复、工单并发更新和半写入失败。双副本用两个应用实例、独立 Redis 连接池和同一个内存 Redis 仿真实例；进程重启测试另用真实回环 HTTP。工作区测量脚本对 20 个工作区按并发 2 采样，以 4096 字节报告测冷开、关闭、重开与文件逻辑字节数。

[本地验收记录](docs/acceptance.md) · [部署与恢复](deploy/README.md) · [架构与实施计划](enterprise-harness-plan.md) · [通用助手执行设计](docs/core-agent-implementation-plan.md) · [多助理协作与长任务实施计划](docs/multi-agent-implementation-plan.md) · [产品定位](PRODUCT.md) · [界面设计](DESIGN.md)

[高可用交互式技术方案](SuperAgent_Python_高可用与零停机滚动发布_交互式技术方案.html) · [高可用技术博客](SuperAgent_Python_高可用与零停机滚动发布_技术博客.html)

## 通用 Agent 与长任务

打开标准聊天，首次使用时会自动选中「通用助手」并创建会话。曾经使用过的账号会回到上次打开的智能体，也可以在智能体列表中切换。在原输入框里发消息、添加附件、点名技能即可。日常问题直接回答，长委托可在同一会话中跨轮执行。实际分析请选择业务模型，离线 demo 模型用于验证执行流程。

一次委托以模型的最终文字结束：普通对话和没有声明验收的技能任务不需要调用完成工具，最终回答流式显示并保留在对话里。只有选定的技能在 SKILL.md front matter 写了 `acceptance: evidence`（内置的 `reporting` 与 `evidence-analysis` 默认如此）时，才需要先用 `plan_delivery` 登记验收步骤，再用 `submit_conclusion` 提交结论、引文和逐项 checks。回复结束时任务仍未交付，服务会带上原因和未完成项续跑。系统提示会写明会话工作目录；没有选择且工作区为空时，模型会先询问项目位置，所以提前在会话工具中选定项目目录可以省去这一步。离线 demo 模型把参数 `usage` 设为 `realistic` 时，会按托管模型的量级上报用量，用于验证预算路径。

通用助手与自建 Agent 共用会话配置和原生工具装配。默认启用「持续执行与交付验收」。上传模型支持的图片、音频、视频和 PDF 时，会按模型卡传递原生媒体块。模型输出的媒体随回复显示。在聊天面板中关闭此选项，即可在**同一会话**使用原生发送、排队、调整顺序和流式回复。浏览器按账号和会话记住选择。关闭服务端长任务受理后，仍可使用内置助手的标准聊天。

例如，发送「查询北京未来一周的天气并列成表」，助手可以调用实时预报工具，在聊天中返回带来源的 Markdown 表格。当前会话装备的工作区、MCP 和浏览器工具参与普通查询及技能执行。运行需要用户批准的工具时，审批卡片显示在同一对话。

也可以附上一份 UTF-8 文本并发送「使用 evidence-analysis 核对材料中的事实、原因和未知项」。助手固定技能版本，按来源登记步骤，并把发现和原文引文放回对话。执行期间继续发消息可以补充要求，刷新后仍可在原对话查看进度、回复和下载。

生成科研态势报告时，附上 WOS 文件并发送「按 research-landscape-report 生成报告，领域：人工智能，Word 也要」。缺少输入时助手在聊天中追问。预检在本机执行，远程嵌入需在对话内确认。如服务端未预配 `SILICONFLOW_API_KEY`，可在同一条回复的密码框提交本次报告用的 SiliconFlow 密钥。在聊天框粘贴完整的 `SILICONFLOW_API_KEY=…` 会切换到密码框。提交凭据和同意远程处理是两个独立操作，两者齐备后原报告自动继续。凭据按用户和执行编号加密，仅向该报告的执行进程提供，结束后清除当前记录中的密文。验收通过后，从回复下载文件或完整 ZIP。要基于该会话最近验收的报告制作演示稿，可回复「使用 research-landscape-ppt 全文导出」，也可附上已复核的逐页大纲 JSON。

| 配置项 | 作用 |
|---|---|
| `HARNESS_CORE_RUNS` | 本地默认开启，生产默认关闭。关闭后保留已有任务查询、取消、下载和后台处理。 |
| `HARNESS_RUN_MAX_REPLIES`、`HARNESS_RUN_TOKEN_BUDGET`、`HARNESS_RUN_TIMEOUT` | 每个任务默认 16 轮、600000 加权 token、14400 秒。加权用量 = 非缓存输入 + 输出 + 缓存读取 × `HARNESS_RUN_CACHE_WEIGHT`（默认 0.2），在每次模型调用前检查：用到 `HARNESS_RUN_SOFT_RATIO`（默认 0.7）时提醒模型聚焦交付，用尽后只保留 `submit_conclusion`。回复结束仍未提交结论时暂停，用户可追加预算，续跑会带上原因和未完成项 |
| `HARNESS_RUN_CONTINUATION_LIMIT` | 回复结束但未满足交付条件时，不带用户输入自动续跑的次数上限，默认 2。超过后等待用户选择继续、补充要求或取消 |
| `HARNESS_REPORT_SKILL_DIR`、`HARNESS_REPORT_PYTHON` | 运营者登记的科研报告 Skill 目录与 Python 解释器。已装备的同名包须匹配默认目录指纹，或匹配运营者显式登记的兼容版本。 |
| `HARNESS_PPT_SKILL_DIR`、`HARNESS_PPT_PYTHON` | 可选的演示稿 Skill 与含 python-pptx 的解释器。 |
| `HARNESS_DATA_DIR` | 保存 `core-runs/inputs`、`snapshots`、`jobs`。备份和恢复时需与数据库配套。 |
| `HARNESS_ALLOWED_STDIO_COMMANDS` | 新增 stdio MCP 允许的命令精确列表，默认 `[]` 表示全部禁止，同时覆盖直接注册和资源库入口。确有需要时配置受控可执行文件的绝对路径；设为 `null` 会关闭限制，不建议生产使用。已有工作区配置仍需单独盘点。 |
| `HARNESS_TRUSTED_MCP_ANNOTATIONS` | 允许信任其 `readOnlyHint` 的 MCP 客户端名称列表，默认 `[]`。其他 MCP 的自报只读标注不会绕过工具审批；每次装配都会重新应用该策略。 |

AgentScope 2.0.13 新增的工作区文本读取、编辑接口在本服务中保持关闭，不绕过既有工具审批和已发布报告下载边界。模型因输出长度上限终止时，普通对话保留当前内容并标记为部分完成；需要验收的任务继续受 `HARNESS_RUN_CONTINUATION_LIMIT` 约束。升级已有数据库前先创建快照，再执行 `python -m super_agent.migrate`，以应用包含会话列表索引在内的 Alembic 迁移。

升级受管 Skill 时，先比对可信安装源与工作区包的完整快照摘要，用部署的解释器运行本地预检。需要并行支持多个版本时，在 `HARNESS_DATA_DIR/core-runs/registered-versions/<技能名>.json` 保存已核对的 SHA-256 字符串数组。服务受理时读取该文件，只按完整指纹匹配；新版本沿用该技能配置的解释器、启动参数和交付契约。默认目录和旧执行固定的快照仍可使用。实际任务的远程处理需在聊天里单独授权。

受管脚本在本地工作区通过独立进程运行。多 API 实例使用同一个 PostgreSQL、Redis 与作业目录。多台机器还需要实际验证持久卷上的文件锁、原子重命名、硬链接、作业存活及接管。上线前运行既有迁移入口 `python -m super_agent.migrate`。停止灰度时先关闭新委托受理，再等待活动任务结清。

## 许可证

项目代码采用 [MIT](LICENSE)。`web_ui/` 包含基于 AgentScope 2.0.12 示例修改的代码，见 [AgentScope Apache 2.0 许可证](licenses/agentscope-LICENSE)。随界面分发的字体附有 [Inter](web_ui/frontend/public/fonts/inter-OFL.txt) 和 [JetBrains Mono](web_ui/frontend/public/fonts/jetbrains-mono-OFL.txt) 的 OFL 许可。
