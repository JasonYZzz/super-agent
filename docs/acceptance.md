# 本地验收记录

以下记录注明各次验收使用的版本与环境。`.runtime/` 中的日志和截图保存在执行机上。复核当前锁定版本时，请从[本地启动](../README.md#在本机运行)与[浏览器回归步骤](../README.md#本地-web-ui)开始，用本次运行输出的目录查找证据。

## AgentScope 2.0.13 本地复核（2026-12-09）

- `uv run --frozen pytest -q -rs` 通过 66 项。真实 PostgreSQL/Redis 副本用例跳过，本机命令路径缺少 `pg_ctl` 和 `initdb`。
- `super_agent.demo` 在新的临时目录完成 9 个离线检查点，包括待批重启、报告下载和快照恢复。恢复后报告仍为 130 字节，SHA-256 与下表的工单样例一致。
- `pnpm --dir web_ui build` 完成前端和示例后端构建。Vite 提示部分压缩后的资源超过 500 kB。本次未复跑浏览器交互或集群部署。

## AgentScope 2.0.12 初始验收（2026-11-23）

2026-11-23 在 macOS arm64、Python 3.11 环境执行。应用从锁文件安装 PyPI 的 AgentScope 2.0.12，本地参考源码 HEAD 为官方 v2.0.12（28ab5ef6）。所有模型调用、身份验证、业务调用与工作区测试均可在本机完成。

### 运行证据

| 验收项 | 实际观测 |
|---|---|
| 会话、计划与审批 | 回环 HTTP 提交后取得 queue_item_id。原生 TaskCreate 记录任务，查询 DEMO-1 后由 SSE 返回 publish_report 的确认请求，停服重启后仍为 awaiting_permission。原会话确认后继续运行，TaskUpdate 将任务标为 completed，历史消息含报告回执 |
| 文件与恢复 | 报告 130 字节，SHA-256 为 `0b0b481691860a79fe50389a012ec36fa75a11f87b9674211ff9d4ec8c20e3eb`。再次重启后旧 token 和新 token 均下载相同内容；将停服快照恢复至另一个数据目录后仍可通过同一会话下载。四次独立启动连同业务流程共耗时 4.89 秒 |
| 两个 API 实例 | 实际创建两个原生应用、两份 RedisMessageBus 和独立连接池，共享同一个 fakeredis 和同一个 SQLite 文件。在 A 提交，B 能看到待批状态、批准、拒绝或中断。已发布产物能由 A 签发、B 下载 |
| 身份与共享 | 本机生成 RSA 密钥，以回环 HTTP 提供 JWKS。签名、audience、过期验证与租户映射走实际 JWT 代码。同 subject、不同 tenant 无法互读会话；客户端提交的身份头不改变资源归属。共享策略验证 read、edit 和撤回 |
| 资源作用域与卸载 | reporting Skill 播种成功。本地 stdio MCP 启动独立子进程，发现并调用其工具后从目标会话移除。相邻会话的 MCP 列表和卸载文件独立，清理一侧后另一侧仍可读取。上游 Agent 级用例另覆盖触发压缩与工具截断 |
| 授权与数据一致性 | 修改待批参数返回 409；拒批或中断后无报告回执。过期或路径不匹配的 token 被拒，文件被改变时返回 409。六个并发工单更新重试只产生一个回执和一次修订。删除会话后旧 token 返回 404，已发布文件按保留约定留存 |
| 故障与预算 | 模拟写入部分文件后出现 ENOSPC，失败会话没有可下载产物，另一会话仍成功。用空目录替换已绑定卷时阻止工作区使用，恢复原卷后能读回原文件。预算耗尽后模型以文本收尾 |
| 部署逻辑 | SQLite 上重复执行迁移成功，Docker 与 K8s manager 的会话分配返回各自独立的 ID。镜像输入、Job、两个 API 和工作区 RBAC 已提供，生产清单经 YAML 解析 |

端到端原始结果（`.runtime/acceptance/run-e3tni4be/acceptance.json`） · 生成的 Markdown 报告（`.runtime/acceptance/run-e3tni4be/report.md`） · 运行日志（`.runtime/acceptance/run-e3tni4be/server.log`）

## 执行循环与预算（2026-11-24）

通用助手会话 `7205d39a`（整理对外 API 接口文档）暴露了执行循环的问题：5 轮回复共 15 次模型调用消耗 308,327 token 后停在任务预算，实际输出只有 11,238 token，文档文件没有写成。单回复预算把每次调用重复发送的上下文计入，托管模型一次调用就超过阈值，回复被强制收尾且完成工具一并禁用，随后以空输入反复重拉。设计依据见 [通用助手的对话与执行设计](core-agent-implementation-plan.md) 的「执行循环与预算」。

| 项目 | 验收动作与结果 |
|---|---|
| 预算护栏 | 加权用量核对：13,007 输入（其中 12,000 为缓存读取）加 101 输出，缓存按 0.2 折算为 3,508，权重为 1 时回到原值 13,108。达到软阈值只注入一次提示且工具不变；超过上限只保留 `submit_conclusion` 并只告知一次；没有完成工具的会话以无工具的文字收尾；下一轮开始时清除上一轮的提示 |
| 普通对话 | 脚本模型先读委托再以文字结束：1 轮交付，结论只取最后一次工具调用之后的文字，工具调用之前的叙述不计入；用量记录为 2 次模型调用、1 次工具调用，事件中没有续跑 |
| 多步工具任务 | 真实量级用量下，10 次写入、1 次读取和 1 次最终回答在一轮内完成，共 12 次模型调用，单轮输入超过原先 32K 的单回复预算，文件内容正确。任务预算调到 30,000 后，任务在预算处暂停，越界的工具调用被拒绝，追加预算后的第 2 轮带着续跑说明完成 |
| 技能任务 | 未声明验收的技能按普通任务执行并以文字结束，不经过 `plan_delivery`。声明验收的 `evidence-analysis` 在模型提前结束后续跑一次，续跑说明写明缺少的步骤，第 2 轮登记 3 条验收步骤并提交。连续续跑两次后停下等待用户，用户选择继续后重新计数 |
| 迭代上限与目录 | 达到框架的 50 次迭代上限时以当前结论交付并标记为未全部完成。系统提示包含文件工具的工作目录和用户为会话选定的目录，工作区为空时提示模型先询问项目位置 |
| 内置助手提示词 | 旧版本创建的内置助手在下次访问时更新为当前提示词，其它配置保持不变；运营方改过的提示词不被覆盖 |

项目测试 60 项通过、1 项跳过（需要本机 PostgreSQL 与 Redis 的副本测试）。浏览器回归的 27 个具名检查点通过，其中新增「执行记录显示预算用量」和「普通对话的回答在完成后仍只显示一次」。浏览器结果（`.runtime/web-acceptance/tmpbbkchb4f/acceptance.json`） · 回答截图（`.runtime/web-acceptance/tmpbbkchb4f/answer.png`）

以上验证使用离线 demo 模型。真实模型下各类任务的轮数、用量和交付质量，需要在重启本地服务后用业务模型复跑原任务来确认。

## Web UI 深度验收（2026-11-23）

截图中的错误已在临时会话复现。原界面允许选择 Accept Edits，保存时会话接口返回 403 和 `Unsupported permission mode`。修复后服务默认开放 AgentScope 的全部五种模式，业务工具沿用原生模式决策，建议规则可持久化且不能伪造；工作目录选择与报告列表同时显示，目录浏览和回执过滤的报告清单使用独立参数。复现记录（`.runtime/inspect-ui.log`） · 当前实例只读复核（`.runtime/deep-live.json`）

| 项目 | 验收动作与结果 |
|---|---|
| 原有会话 | 端口 8000 的两个会话在更新前均空闲、队列为空。更新沿用原数据目录。Chrome 通过 5173 逐一打开会话，核对本地时间、权限选项和报告列表，检查时没有向原有会话发送写请求 |
| 会话与模型 | 在独立数据库创建会话，核对继承的本地模型，重命名、删除并返回原会话。旧格式的模型配置也能按凭据匹配模型卡。发送文本附件后在消息中查到附件内容 |
| 审批与键盘 | 在待审批状态用 Enter 打开工作区弹窗，服务端继续等待审批。点击同意后产生报告；在另一会话中用方向键选中“否”并回车，该会话进入空闲且报告列表为空 |
| 工作区与恢复 | 实际浏览器从报告列表下载文件，比对文件名、字节数和 SHA-256。独立 HTTP 验收还覆盖审批挂起时重启、再次启动后下载、离线快照恢复 |
| 日程 | 上海时区浏览器将 UTC 午夜任务显示为 08:00。通过页面创建单次任务，核验开始与截止之差小于一分钟；从列表删除另一项任务后，服务记录和日历同步更新。当前实例关闭调度器，页面提示自动执行依赖调度实例 |
| 管理页 | 浏览七个管理入口。创建本地测试凭证，检查 MCP 与技能无来源时的空状态、频道未注册提供方提示、知识库与语音配置的创建弹窗。另在关闭知识库的服务上用移动视口确认明确的禁用状态 |
| 构建与回归 | 项目 26 项测试、AgentScope 权限与工作区 257 项测试、Hub 86 项测试、原生知识库与语音配置 82 项测试均通过。前后端构建通过。本次变更涉及的 21 个前端文件通过 Prettier 和 ESLint 检查 |

浏览器验收记录包含 23 个具名检查点，覆盖页面未捕获异常和 HTTP 4xx/5xx 检查。启动和复跑命令见项目 README 的“本地 Web UI”。浏览器原始结果（`.runtime/web-acceptance/tmpgrlvmttt/acceptance.json`） · 审批截图（`.runtime/web-acceptance/tmpgrlvmttt/approval.png`） · 结果截图（`.runtime/web-acceptance/tmpgrlvmttt/result.png`） · 工作区恢复记录（`.runtime/acceptance/run-on5ojyq7/acceptance.json`）

真实云模型与嵌入服务、第三方频道收发、麦克风与语音引擎、企业 IdP 和多节点生产部署仍需在对应环境联调。知识库上传链路与语音配置的原生测试使用本地替身。Vite 构建保留了浏览器依赖兼容提示和部分资源超过 500 kB 的体积提示。项目测试（`.runtime/deep-project-tests.log`） · 运行时测试（`.runtime/deep-upstream-tests.log`） · 知识库与语音测试（`.runtime/deep-managed-tests.log`） · 构建日志（`.runtime/deep-build.log`）

## MCP 与 Skill 中心闭环（2026-11-23）

默认注册 GitHub MCP Registry 和 ClawHub，支持内部镜像、可选令牌及自定义 Hub 注入。普通登录用户可以安装和管理自己的资源池，并装配到其会话工作区。MCP 密钥不会通过资源池视图回传；停用项不能加入新工作区，删除资源池记录不会移除已装配副本。ClawHub 下载保留上游原始版本号，避免把展示日期误作下载版本。

确定性浏览器验收实际完成中心搜索、MCP 表单安装、停用/启用、工作区装配和工具列表，以及 Skill 安装、下载与工作区装配，未出现页面异常。Hub 浏览器结果（`.runtime/hub-ui-acceptance.json`）。正式本地实例还实际读取了两个公共目录，GitHub 返回 `markitdown`，ClawHub 返回 `warapp-mcp`，均带后续游标。公共目录的可用性和频率限制由对应服务决定。

## 官方副本初始验证

深度验收适配前，已完整复制相邻源码库的 examples/web_ui 到当前项目的 web_ui。250 个源文件逐一核对相对路径和 SHA-256，包括隐藏文件、前后端与锁文件。安装和构建生成的 node_modules、dist 独立核算。冻结锁文件安装、前端 TypeScript/Vite 构建与 Node 后端 TypeScript 构建成功。副本核对记录（`.runtime/web-ui-copy.json`） · 构建日志（`.runtime/web-build.log`）

从当前项目副本启动 Vite，在 Chrome 中填写服务地址、进入“本地工单”、发送消息、点击“1. 是”，刷新后读取最终回执。随后通过浏览器请求签发和领取报告，验证文件长度与 SHA-256，一轮验收内未出现浏览器脚本异常。官方界面会读取知识库目录，本地 Web 验证实例启用了原生知识库管理器和磁盘 Qdrant。此测试覆盖目录访问，未调用企业 embedding 模型。浏览器验收记录（`.runtime/web-acceptance/tmpxxrlpz73/acceptance.json`） · 审批截图（`.runtime/web-acceptance/tmpxxrlpz73/approval.png`） · 结果截图（`.runtime/web-acceptance/tmpxxrlpz73/result.png`）

## 初始测试与容量样本

16 项项目集成测试全部通过，运行命令为 `uv run --frozen pytest -q`。另从同标签源码目录调用 14 组原生测试，共 123 项通过，包含 Workspace Offload、Agent 装配、MCP/Skill、下载凭证、会话锁、SSE、资源共享、中间件工厂、HITL、预算、调度和输入队列。项目测试输出（`.runtime/project-tests.log`） · 原生测试输出（`.runtime/upstream-tests.log`）

`uv run --frozen python scripts/measure_workspace.py` 在并发 2 下创建 20 个全新工作区，每个发布一份 4096 字节报告，逐个关闭、重开并读回。采用 nearest-rank 计算 P95。本机样本为冷开 38.339 ms、关闭 10.634 ms、重开 21.158 ms；每个目录中普通文件的逻辑字节数 P95 为 4755。测量范围是本地 workspace manager、SQLite 绑定与磁盘，不含模型提供方延迟。原始测量结果（`.runtime/benchmark/tmps_z7pgze/result.json`）

生产环境的 IdP 配置、业务系统 SLA、模型效果、实际 PostgreSQL/Redis 高可用、容器资源限制与跨节点 PVC 重挂，需要在对应企业环境完成签收。本轮按本地逻辑测试口径交付。


复现本节的 2.0.12 原生测试时，使用该次验收对应的项目锁文件，并将 AgentScope v2.0.12 源码放在同级的 `../agentscope/`。在 super-agent 根目录执行下列命令。PYTHONPATH 只加入测试目录，agentscope 模块从项目虚拟环境的发布包导入。

```bash
PYTHONPATH=../agentscope/tests uv run --frozen python -m unittest \
  workspace_local_test.TestLocalWorkspaceOffload workspace_local_test.TestLocalWorkspaceWithAgent \
  workspace_local_test.TestLocalWorkspaceMCPScoping workspace_local_test.TestLocalWorkspaceSkills \
  workspace_manager_local_test service_workspace_files_test.DownloadTokenTests \
  service_chat_locking_test session_event_stream_test resource_access_policy_test \
  service_chat_middleware_factory_test hitl_user_confirmation_test middleware_budget_test \
  service_scheduler_test chat_input_queue_test
```
