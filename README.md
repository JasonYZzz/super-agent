# Super Agent Harness

Super Agent Harness 基于 AgentScope 2.0.13，提供 Python API 和 Web 聊天界面。它复用原生会话、工具权限、审批和 SSE，并提供工作区、Skill 与 MCP 管理、可跨轮继续的任务和文件交付。随仓库提供可离线运行的项目进展简报示例。

[助理 Bot 技术评审与架构图](docs/bot-design.html) · [本地启动](#在本机运行) · [Web UI](#本地-web-ui) · [助理委托 API](#助理委托-api) · [部署](deploy/README.md) · [设计与验收](#设计与验收) · [贡献指南](AGENTS.md)

## 在本机运行

后端需要 uv 和 Python 3.11。启动 Web UI 还需要 Node.js 24 和 pnpm。第一次同步从 PyPI 获取依赖，离线验收使用本地确定性模型和回环 HTTP。

```bash
uv sync --frozen --python 3.11
uv run --frozen python -m super_agent.demo
```

验收程序从一个新目录启动服务，创建 Agent、模型凭据和 Session。它通过真实 HTTP 提交任务，订阅原生审批事件，在重启后确认发布，下载并校验报告。随后它用另一个目录恢复停服快照，再通过原会话下载同一产物。命令输出数据目录，内含 `acceptance.json`、`report.md`、服务日志和恢复副本。每次运行使用独立数据，不覆盖之前的结果。

手工试用时，先创建项目助理、示例模型凭据和会话。使用内置通用助手可直接进入标准聊天。下列命令会打印一条带绝对数据目录的启动命令，以及可直接用于 API 的两个 ID。

```bash
uv run --frozen python -m super_agent.demo --prepare --output .runtime/local
```

单机示例同时开启了[单账户群聊](docs/orca-plan/p0-results.md)。在名册中准备两位允许邀请的助理后，进入「群聊」新建群组。普通服务默认关闭群聊，设置 `HARNESS_GROUP_MODE=on` 并重启 API 即可试用。生产升级请先执行扩展表迁移。

[P0、P1 收尾复验](docs/orca-plan/closeout.md)和 [P2 自动化、共享、渠道与远程试用](docs/orca-plan/p2-results.md)记录当前实现及限制。P2 默认关闭。本地先试群日程时设置 `HARNESS_GROUP_MODE=on` 和 `HARNESS_GROUP_AUTOMATIONS=true`，启用定时触发还需单个调度节点。多人共享要求可信 OIDC 身份。外部渠道和设备进程单独配置。

[P1 持续协作试用与验收记录](docs/orca-plan/p1-results.md)涵盖 Bot 主页、单聊邀请、独立话题、交接、汇总和交办。自动接力需在群设置中单独勾选。正式交办会新建私有执行会话，审批和文件查看留在该会话，用户确认后可将摘要发布到原帖。

单机示例的启动命令已开启日程，可直接从交付创建日程草稿。常规服务默认隐藏离线验收模型和旧数据目录中的验收凭证。使用验收命令输出的专用启动入口可继续运行离线示例。也可以从空数据目录启动。服务默认使用 `.runtime/service.sqlite3` 与 `.runtime/workspaces`，仅接受回环连接上的本机身份。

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
    "content": [{"type": "text", "text": "整理会议记录：客户端联调推迟至周五，请生成进展简报。"}]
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

确定性模型用于复验本地材料、审批和交付协议。实际使用时，在「设置 → 凭证管理」添加提供方凭证，然后在聊天输入框底部选择对话模型。选择保存在当前会话；模型参数、备用模型和语音模型在「设置 → 模型设置」中管理。生产进程仅注册实际模型提供方。

## 助理与团队

「助理」展示当前账户的助理名册和团队。可新建研究、写作、审阅或自定义角色，选择负责人及允许邀请的成员建立团队，再进入团队会话分工。工作总览、任务中心、待处理、交付记录在同一页面。聊天侧栏顶部的搜索和 ⌘/Ctrl + K 查找对话标题与消息正文。日程、频道、知识库、技能、MCP 与语音配置可从左侧菜单进入。[完整功能设计与实现](docs/assistant-workspace.md)

### 在原会话中继续工作

在通用助手、本人创建的助理或团队负责人会话中，直接输入要求或添加附件后发送。试用[项目会议记录](examples/project-meeting.md)，输入「使用 project-brief，对照计划列出变化和待确认项，每项引用原文」。也可以选用 decision-review 整理决策依据。普通对话仍可直接发送。项目简报和决策回顾使用本地工作区的技能快照。旧角色尚未装配时，可在委托里点名使用随服务提供的模板，已有的同名角色技能优先。

活动委托接收后续补充。一般交付完成后，直接在原会话输入框写明修改要求，原回复保留在对话中。任务中心按负责助理筛选；交付记录支持查找文字结论与文件。启用调度器的实例可从已完成任务选择「设为日程…」，复核目标、模型、频率、时区和权限后创建。日程使用自己的执行上下文，若需要反复读材料，应在说明中注明有权访问的持续来源。

直接说「在这份报告中加入摘要」即可要求助理读取已发布的 Markdown 并生成新版。多份材料指代不清时，在对话中回答助理的问题。预览里可切换已关联的版本，顶部产物按文档计数。只问「这份报告怎么改」时，助理应先给建议。详细流程见[会话与成果设计](docs/chat-followup-design.md)。

## 助理委托 API

服务启用持久执行时，网页通过 `POST /assistant/messages` 发送消息。先用 `POST /assistant` 获取 `session_id`（无需请求体）；使用已有角色时传该角色的 agent_id 和 session_id。选用已装配的 Skill 时，将 `Skill to use: "技能名称"` 独占一行写入 `text`，其余行是材料和要求。下面使用仓库自带的 `project-brief`。

```json
{
  "session_id": "<通用助手 session_id>",
  "request_id": "brief-001",
  "text": "Skill to use: \"project-brief\"\n周三复盘确认联调改到周五，灰度上线日期仍待研发确认。请分列变更与待确认项。"
}
```

| 操作 | HTTP 入口与约定 |
|---|---|
| 发送新消息 | `POST /assistant/messages`。每条新消息使用新的 `request_id`，网络重试沿用原编号和请求体 |
| 发送附件 | 先用 `POST /run-inputs` 上传 `multipart/form-data` 的 `file`，再传 `attachments: [{"asset":"<返回的 asset>","filename":"<返回的 filename>"}]` |
| 补充活动任务 | 向 `POST /assistant/messages` 发送新消息，并将 `reply_to` 设为原任务的 `id` |
| 直接创建任务 | `POST /runs` 接受 `goal`、`request_id`、可选的 `session_id` 和 `skill_refs: ["evidence-analysis"]`。会话消息接口通过 `text` 指定 Skill |
| 查询结果 | `202` 返回任务视图。检查 `skill_versions` 中是否包含所选 Skill，再用响应 `id` 查询 `GET /runs/{id}`。技能固定失败时，任务可直接进入 `failed`，原因见 `detail` |
| 修订交付 | 对 `revision_available=true` 的结果调用 `POST /runs/{id}/revise`，传入 `version`、新的 `request_id` 和修改要求 `text`。返回独立 Run，`revision_of` 指向原版。修订可通过 `revision/material` 引用上一版用户提供的文字 |
| 搜交付 | `GET /workbench/records?view=deliveries&agent_id=…&q=…` 返回负责助理名下匹配的交付，可用 `next` 游标分页 |
| 查看待办 | `GET /runs?open=1` 返回当前用户在所有会话中未结束的任务，按创建时间倒序，最多 100 条。不带 `open` 时可用 `session_id` 和 `before` 翻阅某一会话 |

[Swagger 的通用助手消息接口](http://127.0.0.1:8000/docs#/tasks/message_assistant_messages_post) · [OpenAPI JSON](http://127.0.0.1:8000/openapi.json)

## 跨会话记忆

使用支持工具调用的聊天模型，在对话里输入「请记住，以后的项目简报先列风险」。按当前会话的权限模式批准保存后，用同一账号为同一个 Agent 新建会话，询问「我偏好的报告格式是什么？」。也可以要求「列出我的记忆」「把报告偏好改为先给摘要」或「忘记报告格式偏好」。内置离线 demo 模型用于确定性流程验收，偏好记忆请用支持相应工具调用的业务模型测试。

服务为每轮对话装配原生 `AgenticMemoryMiddleware`。它在系统提示中提供简短的主题索引，模型通过 `list_memories`、`read_memory`、`save_memory`、`forget_memory` 操作笔记。写操作遵循会话工具权限，修改与删除校验最近读到的修订号。SQLite 或 PostgreSQL 按经验证的用户和 Agent ID 保存主题，索引从同一份记录生成。删除 Agent 时数据库级联清理其笔记。遗忘处理当前笔记，已保存的历史对话遵循会话自己的保留策略。

在 Web 聊天页打开右上角的「聊天面板 → 长期记忆」即可查看、新建、编辑或删除当前用户与当前智能体的记忆。编辑和删除基于打开笔记时的修订号。

## 本地 Web UI

聊天模型列表按 DashScope 凭证配置的官方 Base URL 读取 `/models`，可发现新上线的聊天模型。目录不可用时回退到 AgentScope 随包模型卡。

使用 `demo --prepare` 输出的启动命令可以直接打开本地知识库目录并连接本地界面。自行启动本地 API 时设置 `HARNESS_ALLOWED_ORIGINS='["http://127.0.0.1:5173"]'`。在另一个终端执行 `./scripts/start_web_ui.sh`，然后打开 [本地 Web UI](http://127.0.0.1:5173)。在连接页填写服务地址 `http://127.0.0.1:8000` 和本地显示名 `operator`。准备过示例数据后，可在 Agent 列表打开“项目进展助理”。

在默认的「对话」视图，点击输入框底部的加号，选择「会话工具」即可展开工具栏，设置工作目录或打开「工作区报告」下载已发布的文件。「工作台」视图直接显示这组工具。从聊天消息打开支持预览的文件时，宽屏下可在右侧查看文档并继续对话。从报告弹窗打开预览时，关闭预览即可回到报告列表。

**Office 预览**支持 Word（DOC、DOCX）、Excel（XLS、XLSX）和 PowerPoint（PPT、PPTX）。点击文件可按缩略图或页码跳转，也可用左右方向键翻页、调整缩放和下载原件。Excel 按打印分页展示，PPT 仅显示静态页面。原件上限为 50 MiB，加密文件不支持预览。

在 Python 服务所在机器安装 LibreOffice 和文档所需的中文字体。服务会查找 PATH 下的 `soffice` 或 `libreoffice` 以及 macOS 默认安装目录，也可以在启动前设置环境变量 `HARNESS_SOFFICE` 指向可执行文件。转换不可用时仍可下载原件，DOCX 会尝试显示正文。

预览时浏览器把文件内容提交给当前连接的 Python 服务。服务用独立临时目录转换 PDF，完成后清理临时文件，并按用户和文件内容在内存中缓存最近的预览。连接远程服务时，尚未发送的本地附件需先确认再上传。部署到多用户环境时，应将转换程序放在低权限、限制网络和文件访问的隔离环境中。

文字对话进行中，点击输入框底部加号旁的权限模式即可切换。服务在下一次工具权限检查时读取新模式。已经开始的工具继续执行，已弹出的审批会按新模式重新判定：新模式允许的直接执行，仍需询问的继续等待确认，禁止的按拒绝处理。

在聊天输入框键入 `@` 可浏览并引用工作区中的文件或文件夹。输入 `/` 可选当前工作区的技能、个人技能库中的技能、插件工具、已连接的 MCP 工具和已启用的浏览器工具。选择技能库中的技能时，先加入当前工作区，确认可用后再添加到草稿。也可从输入框加号菜单选择「引用工作区文件」或「技能与工具」。选中的项目随消息交给 Agent，模型仍按会话权限调用工具。也可通过聊天面板从个人库添加技能或 MCP。

前端直接向 Python 服务发送聊天请求。目录结构、构建命令与代码检查见[前端开发指南](web_ui/frontend/README.md)。

浏览器回归需要先启动本项目的 Web UI。下面的命令会创建临时数据和独立 API 进程，自动在 Chromium 中连接、发送消息、同意发布、刷新读取历史，并使用浏览器请求校验下载摘要。它会保存审批和完成状态的截图。可通过 `CHROME_BIN` 指定现有 Chrome 可执行文件，或使用 Playwright 安装的 Chromium。

```bash
uv run --with playwright==1.58.0 playwright install chromium
uv run --frozen --extra local-rag --with playwright==1.58.0 python scripts/verify_web_ui.py
```

### 在聊天首页启用 PPT

本地 API 启动时读取 `HARNESS_PLUGINS`。下面的两个路径需指向已安装依赖的 PPT Master 检出目录和它的解释器。在启动 API 的终端设置后，执行上面的服务启动命令。

```bash
export HARNESS_PLUGINS='{"ppt-master":{"skill_dir":"/path/to/ppt-master-dsh","python":"/path/to/ppt-master-dsh/.venv/bin/python"}}'
```

用已配置聊天模型的助理打开空白会话，点击输入框下方的 **PPT**，按用途浏览技能提供的风格模板，也可以选择自由风格。输入主题后发送，第一阶段确认卡会带入首页选择，可在提交前更换。完成需求、设计和整稿确认后，可在成稿卡下载可编辑的 PPTX。

配套插件支持 v4 时，启动 API 前设置 `PPT_MASTER_TEMPLATE_PLAN=1` 可为新项目启用逐页确认。完整模板沿用首轮样张和固定视觉，阶段二选择内容策略并检查重排页。自由设计可指定整稿视觉。可安装 12 套 Dashi 主题和 10 套非官方品牌主题，每套 5 页。安装步骤、选择规则和原生预检命令见[项目模板库评审](docs/ppt-template-review.md)。

交互式插件的卡片有单独的浏览器回归 `scripts/verify_plugin_cards.py`。默认在 Chromium 中驱动 `ppt-master` 的确认卡和预览卡，直接调用真实的 PPT Master 技能，回执和拒绝都来自技能自身；技能目录和解释器也可来自 `HARNESS_PLUGINS`。加 `--chat` 则用临时数据和空闲端口启动一次性的服务与前端，由离线演示模型在真实对话里走完确认、阶段预览、整稿终审、导出和成稿下载，不需要技能目录，界面默认中文，`--lang en` 换成英文。加 `--output DIR` 保存截图。

```bash
uv run --frozen --with playwright==1.58.0 python scripts/verify_plugin_cards.py \
    --skill-dir /path/to/ppt-master-dsh --python /path/to/ppt-master-dsh/.venv/bin/python
uv run --frozen --with playwright==1.58.0 python scripts/verify_plugin_cards.py --chat
```

## 服务和扩展

| 职责 | 落点 |
|---|---|
| 服务装配 | `app.py` 将官方服务、SQL 记录库、总线、工作区和按会话创建的中间件组合在同一生命周期中 |
| 工作区 | `workspaces.py` 使用原生 Local、Docker 或 K8s manager 分配 ID，按原生作用域发现工具、Skill 与 MCP，供原生 Agent 卸载压缩上下文和长工具结果。扩展核对 SQL 绑定与卷上的随机标记 |
| 资源中心 | 默认注册 GitHub MCP Registry 与 ClawHub。安装进入用户资源池，再从会话面板装配到工作区；「MCP 中心 → 已安装的 MCP」支持粘贴或选择 mcpServers JSON 批量导入，重名时整批回滚。Hub 安装的 MCP 支持按卡片轮换密钥。「技能中心 → 我的技能库」支持导入单个 SKILL.md、技能文件夹或 ZIP，可在其他工作区复用。每包最多 1,000 个文件、共 8 MiB，ZIP 按解压后的文件总量计算，SKILL.md 须位于压缩包根目录或单层技能文件夹内。聊天面板也支持直接配置 MCP、上传工作区技能。`build_app` 的 `mcp_hubs` / `skill_hubs` 参数可注入自定义中心 |
| 工具 | `plugins.py` 提供受会话权限控制的 publish_report，发布后可校验文件长度与 SHA-256。业务系统可经 MCP 接入。 |
| 交互式插件 | `plugin_host.py` 把一个外部技能目录注册为服务端拥有的工具。交互工具是原生外部工具：模型调用后回复停在 `awaiting_external_result`，前端卡片经 `plugin_api.py` 的桥接逐条调用技能命令，桥接只接受该卡片获准的命令、工作区内的项目和当前挂起的调用，回执始终来自技能自己的校验。`ppt_master.py` 接入 PPT Master（`ppt-master`）：确认卡 `ppt_master_confirm`、预览卡 `ppt_master_preview`、导出 `ppt_master_publish` 和状态 `ppt_master_status`。阶段预览的 `budget_s` 由服务端计时，用户开始在卡片上写意见即冻结；到期无人表态时，服务端按技能约定的超时结果继续回复。卡片等待期间，在输入框直接发送的文字交给卡片而不是成为新消息，与原版插件一致：确认卡返回带 `user_note` 的 `pending` 并结束本轮，预览卡把它作为一条针对整稿的修改要求；这段时间输入框不能附带附件和引用。卡片代码在 `web_ui/frontend/src/plugins/`，按插件懒加载 |
| 产物 | 写入前计算摘要，经 Workspace backend 写入并回读核验，最后提交 SQL 回执。下载限定该 owner 和会话已提交的文件，60 秒签名绑定 owner、Agent、会话和路径，下载时再次校验大小与摘要 |
| 身份与共享 | `identity.py` 验证 JWT 的 RS256 签名、issuer、audience、有效期、subject 和租户 claim。`boundary.py` 用验证后的 owner 替换外部身份头。共享策略读取运营方维护的资源引用，示例见 `config/grants.example.json` |
| 版本与预算 | `templates/project-assistant.v1.json` 为可发布的 Agent 配置。新版本创建独立 Agent ID，旧会话保留原 ID。`budget.py` 在每次模型调用前按加权 token 计量，缓存读取按折扣计入；`policy.py` 在受理时为任务固定执行策略：普通会话以交付为止，只有显式限额的任务在用尽预算后只保留完成工具。运行日志包含模型用量、审批决定、回执及关联 ID |
| 上下文引擎 | `context_engine.py` 是通用助手会话里唯一的模型窗口安装方。完整消息记录保持不动，每次请求只发送由它投影出的窗口：`context_meter.py` 估算各分区与工具声明的 token，较早的长回执先裁成首尾片段（全文另存，可按需读回），仍有压力时才把较早的闭合工具轮摘要成检查点。用户原话逐字保留；摘要经候选、校验和条件提交后才被依赖（`context_store.py`，表 `harness_context_checkpoint`、`harness_context_pointer`）。提供商报超窗时只重发一次更小的请求，账户欠费直接报告。`GET /runs/{id}/context` 只返回计量与检查点元数据 |
| 数据 | 框架管理会话、消息、权限状态与任务。扩展表保存工作区标记、委托、顺序事件、报告索引与记忆主题。生产迁移入口为 `python -m super_agent.migrate` |

增加业务模块时，在 `app.py` 的会话中间件工厂注册新的 `MiddlewareBase`，由 `list_tools()` 返回带输入 schema 的 FunctionTool。使用经过验证的 owner 和当前会话绑定的工作区。工作区文件通过 workspace.get_backend() 访问。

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
| MCP_URL、TOKEN_BUDGET、TRACE | 默认 MCP 服务地址，按工作区作用域装配；TOKEN_BUDGET 是单次回复的加权 token 上限，默认 1000000，只用于拦住其他 Agent 失控的回复，通用助手自己的回复只在运营方显式写出它时受其约束；TRACE 启用原生 TracingMiddleware，导出还需要进程配置 OpenTelemetry SDK provider 与 Collector |
| AGENTIC_MEMORY | 默认 true，启用当前用户和 Agent 专属的跨会话记忆 |
| MEMORY_ASYNC_RETRIEVAL | 默认 false。设为 true 后，原生中间件额外使用当前聊天模型在后台选择相关主题，在推理检查点注入正文 |
| LOCAL_RAG | 供单进程本机 Web UI 使用。以 `--extra local-rag` 安装依赖并设为 true 后，装配原生 CollectionPerKbManager、本地持久化 Qdrant、BlobStore 与索引 worker。文档向量化需要选择已配置的 embedding 模型 |
| SESSION_PERMISSION_MODES | 会话菜单与会话写接口共用的模式列表，默认开放 AgentScope 的全部五种模式，须包含 `default`。服务通过 `GET /openapi.json` 的 `x-harness` 提供这些设置 |
| SCHEDULER | 默认关闭。需要 Cron 时，在共享后端且仅有一个调度所有者的部署中开启 |
| PLUGINS | JSON 对象，键为插件 ID，目前支持 `ppt-master`，例如 `{"ppt-master": {"skill_dir": "/path/to/ppt-master-dsh", "python": "/path/to/ppt-master-dsh/.venv/bin/python"}}`。需要本地工作区；技能目录或解释器不可读时服务拒绝启动。启用后对话的系统提示会列出插件，模型用 `load_skill("ppt-master")` 读取技能说明；消息里写「使用 ppt-master …」可直接选定。`GET /openapi.json` 的 `x-harness.plugins` 列出已启用的插件 |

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

本地基线覆盖跨副本审批、拒绝与中断、租户同名主体的归属、权限撤回、预算收尾、真实 stdio MCP 调用、Skill 播种、会话卸载、缺卷恢复、委托幂等受理和半写入失败。双副本用两个应用实例、独立 Redis 连接池和同一个内存 Redis 仿真实例；进程重启测试另用真实回环 HTTP。工作区测量脚本对 20 个工作区按并发 2 采样，以 4096 字节报告测冷开、关闭、重开与文件逻辑字节数。

[本地验收记录](docs/acceptance.md) · [部署与恢复](deploy/README.md) · [当前实现与竞品对照](docs/bot-design.html) · [助理与团队操作手册](docs/assistant-workspace.md) · [产品定位](PRODUCT.md) · [界面设计](DESIGN.md)

[高可用交互式技术方案](SuperAgent_Python_高可用与零停机滚动发布_交互式技术方案.html) · [高可用技术博客](SuperAgent_Python_高可用与零停机滚动发布_技术博客.html)

## 通用 Agent 与长任务

打开标准聊天，首次使用时会自动选中「通用助手」并创建会话。曾经使用过的账号会回到上次打开的智能体，也可以在智能体列表中切换。在原输入框里发消息、添加附件、点名技能即可。日常问题直接回答，长委托可在同一会话中跨轮执行。实际分析请选择业务模型，离线 demo 模型用于验证执行流程。

一次委托以模型的最终文字结束：普通对话和没有声明验收的技能任务不需要调用完成工具，最终回答流式显示并保留在对话里。只有选定的技能在 SKILL.md front matter 写了 `acceptance: evidence`（内置的 `project-brief`、`decision-review`、`reporting` 和 `evidence-analysis` 均声明此协议）时，才需要先用 `plan_delivery` 登记验收步骤，再用 `submit_conclusion` 提交结论、引文和逐项 checks。回复结束时任务仍未交付，服务会带上原因和未完成项续跑。系统提示会写明会话工作目录；没有选择且工作区为空时，模型会先询问项目位置，所以提前在会话工具中选定项目目录可以省去这一步。离线 demo 模型把参数 `usage` 设为 `realistic` 时，会按托管模型的量级上报用量，用于验证预算路径。

通用助手与自建 Agent 共用会话配置和原生工具装配。服务开启持久执行时，助理和团队负责人会话直接记录执行过程，已受理的工作可以继续补充要求。上传模型支持的图片、音频、视频和 PDF 时，会按模型卡传递原生媒体块。受邀成员和未启用持久执行的服务保留原生聊天、队列及审批。浏览器中原有的模式偏好不再控制发送路径。

例如，发送「查询北京未来一周的天气并列成表」，助手可以调用实时预报工具，在聊天中返回带来源的 Markdown 表格。当前会话装备的工作区、MCP 和浏览器工具参与普通查询及技能执行。运行需要用户批准的工具时，审批卡片显示在同一对话。

也可以附上一份 UTF-8 文本并发送「使用 evidence-analysis 核对材料中的事实、原因和未知项」。助手固定技能版本，按来源登记步骤，并把发现和原文引文放回对话。执行期间继续发消息可以补充要求，刷新后仍可在原对话查看进度、回复和下载。

生成科研态势报告时，附上 WOS 文件并发送「按 research-landscape-report 生成报告，领域：人工智能，Word 也要」。缺少输入时助手在聊天中追问。预检在本机执行，远程嵌入需在对话内确认。如服务端未预配 `SILICONFLOW_API_KEY`，可在同一条回复的密码框提交本次报告用的 SiliconFlow 密钥。在聊天框粘贴完整的 `SILICONFLOW_API_KEY=…` 会切换到密码框。提交凭据和同意远程处理是两个独立操作，两者齐备后原报告自动继续。凭据按用户和执行编号加密，仅向该报告的执行进程提供，结束后清除当前记录中的密文。验收通过后，从回复下载文件或完整 ZIP。要基于该会话最近验收的报告制作演示稿，可回复「使用 research-landscape-ppt 全文导出」，也可附上已复核的逐页大纲 JSON。

| 配置项 | 作用 |
|---|---|
| `HARNESS_CORE_RUNS` | 本地默认开启，生产默认关闭。关闭后保留已有任务查询、取消、下载和后台处理。 |
| `HARNESS_RUN_POLICY` | `autonomous`（默认）：通用会话的任务持续执行到交付，回复的轮数只是让出调度的边界，累计用量只展示，四小时总时限改为可选的 `timeout_seconds`；请求带 `token_limit`、`round_limit` 或 `timeout_seconds` 时按限额执行。`capped`：新任务沿用下面的预算、轮数和总时限。显式写出任一 `HARNESS_RUN_*` 预算类设置（最大轮数、token 预算、自动追加、续跑上限）或 `HARNESS_TOKEN_BUDGET`，同样使新任务按 `capped` 执行；旧任务保留受理时的策略 |
| `HARNESS_RUN_MAX_REPLIES`、`HARNESS_RUN_TOKEN_BUDGET`、`HARNESS_RUN_TIMEOUT` | 按 `capped` 执行的任务默认 16 轮、600000 加权 token、14400 秒。加权用量 = 非缓存输入 + 输出 + 缓存读取 × `HARNESS_RUN_CACHE_WEIGHT`（默认 0.2），在每次模型调用前检查：用到 `HARNESS_RUN_SOFT_RATIO`（默认 0.7）时提醒模型聚焦交付，用尽后只保留 `submit_conclusion`。通用会话有成功的工具进展时可自动追加一段预算并继续，默认最多四次（`HARNESS_RUN_AUTO_EXTENSIONS=0` 可关闭）。到达续跑上限或缺少进展时仍可手动追加。累计加权用量单独记账。通用助手会话的输入长度由上下文引擎管理，其余 Agent 保留 AgentScope 在每次推理前按模型窗口 80% 进行的压缩 |
| `HARNESS_CONTEXT_TRIM_RATIO`、`HARNESS_CONTEXT_COMPRESS_RATIO`、`HARNESS_CONTEXT_TARGET_RATIO` | 窗口压力线，分母是模型窗口减去输出预留和余量后的输入上限：默认 0.8 起裁剪较早的长回执，0.92 起摘要较早的工具轮，0.55 为压缩后的目标 |
| `HARNESS_CONTEXT_OUTPUT_RESERVE`、`HARNESS_CONTEXT_MARGIN`、`HARNESS_CONTEXT_UNKNOWN_WINDOW`、`HARNESS_CONTEXT_UNKNOWN_OUTPUT` | 输出预留默认 8192，请求自带 `max_tokens` 或模型卡声明 `output_size` 时取其中较小者；余量默认 1024 且不低于窗口的 5%。没有模型卡的路由可按保守档案计量，默认不另设 |
| `HARNESS_CONTEXT_ENGINE` | 默认 true。设为 false 后，通用助手会话不再由上下文引擎安装窗口，回到 AgentScope 自带的记录压缩；已提交的检查点保留，重新开启后继续使用。回滚时先把 `HARNESS_RUN_POLICY` 设为 `capped`，需要时再关闭它 |
| `HARNESS_RUN_CONTINUATION_LIMIT` | 回复结束但未满足交付条件时，不带用户输入自动续跑的次数上限，默认 2。超过后等待用户选择继续、补充要求或取消 |
| `HARNESS_RUN_STALL_ROUNDS`、`HARNESS_RUN_LENGTH_CONTINUATIONS` | 自主任务连续多少轮没有新的工具进展就判定停滞并等待用户，默认 3；回答被输出长度上限截断后续写几次，默认 2 |
| `HARNESS_REPORT_SKILL_DIR`、`HARNESS_REPORT_PYTHON` | 运营者登记的科研报告 Skill 目录与 Python 解释器。已装备的同名包须匹配默认目录指纹，或匹配运营者显式登记的兼容版本。 |
| `HARNESS_PPT_SKILL_DIR`、`HARNESS_PPT_PYTHON` | 可选的演示稿 Skill 与含 python-pptx 的解释器。 |
| `HARNESS_DATA_DIR` | 保存 `core-runs/inputs`、`snapshots`、`jobs` 和按会话存放整份工具回执的 `core-runs/observations`。备份和恢复时需与数据库配套。 |
| `HARNESS_ALLOWED_STDIO_COMMANDS` | 新增 stdio MCP 允许的命令精确列表，默认 `[]` 表示全部禁止，同时覆盖直接注册和资源库入口。确有需要时配置受控可执行文件的绝对路径；设为 `null` 会关闭限制，不建议生产使用。已有工作区配置仍需单独盘点。 |
| `HARNESS_TRUSTED_MCP_ANNOTATIONS` | 允许信任其 `readOnlyHint` 的 MCP 客户端名称列表，默认 `[]`。其他 MCP 的自报只读标注不会绕过工具审批；每次装配都会重新应用该策略。 |

AgentScope 2.0.13 新增的工作区文本读取、编辑接口在本服务中保持关闭，不绕过既有工具审批和已发布报告下载边界。模型因输出长度上限终止时，普通对话带着已输出内容的结尾续写，重续 `HARNESS_RUN_LENGTH_CONTINUATIONS` 次仍未结束，才把已输出的各段合成一份并标记为部分完成；需要验收的任务继续受 `HARNESS_RUN_CONTINUATION_LIMIT` 约束。升级已有数据库前先创建快照，再执行 `python -m super_agent.migrate`，以应用包含会话列表索引在内的 Alembic 迁移。

升级受管 Skill 时，先比对可信安装源与工作区包的完整快照摘要，用部署的解释器运行本地预检。需要并行支持多个版本时，在 `HARNESS_DATA_DIR/core-runs/registered-versions/<技能名>.json` 保存已核对的 SHA-256 字符串数组。服务受理时读取该文件，只按完整指纹匹配；新版本沿用该技能配置的解释器、启动参数和交付契约。默认目录和旧执行固定的快照仍可使用。实际任务的远程处理需在聊天里单独授权。

受管脚本在本地工作区通过独立进程运行。多 API 实例使用同一个 PostgreSQL、Redis 与作业目录。多台机器还需要实际验证持久卷上的文件锁、原子重命名、硬链接、作业存活及接管。上线前运行既有迁移入口 `python -m super_agent.migrate`。停止灰度时先关闭新委托受理，再等待活动任务结清。

## 许可证

项目代码采用 [MIT](LICENSE)。`web_ui/` 包含基于 AgentScope 2.0.12 示例修改的代码，见 [AgentScope Apache 2.0 许可证](licenses/agentscope-LICENSE)。随界面分发的字体附有 [Inter](web_ui/frontend/public/fonts/inter-OFL.txt) 和 [JetBrains Mono](web_ui/frontend/public/fonts/jetbrains-mono-OFL.txt) 的 OFL 许可。
