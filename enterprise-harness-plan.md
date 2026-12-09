# 基于 AgentScope 2.0.13 原生服务的企业 Agent Harness 实施计划

**架构决策（2026-11-23；2026-12-09 升级）**　服务入口采用稳定版 `agentscope==2.0.13` 的 Agent Service。`super-agent` 装配官方服务与业务扩展，框架负责消息入队、会话状态、模型和工具执行、权限确认、事件回放与后台唤醒。**本期以一个带工作区的普通会话作为最小完整交付单元，SOP 延后。** [初版架构图（2.0.12）](docs/architecture.html) · [官方架构][service]

**试点完成条件**　企业用户从 Web UI 或原生 HTTP 创建会话，Agent 在绑定工作区中读取输入、调用经授权的工具、保存并交付结果。用户可以在流中确认或中断，刷新后能读到最终消息；服务重建后，原会话能重新打开原工作区并下载内容一致的文件。生产候选后端还须通过跨所有者和跨会话隔离测试。

**本地实施已交付（2026-11-23）**　当前工程已含可运行服务、工单与报告扩展、工作区绑定校验、离线验收和生产部署模板。根据本轮约定，验收使用本地业务数据与模型，部署环境的实测项单独保留。[运行手册](README.md) · [执行证据](docs/acceptance.md) · [生产部署](deploy/README.md)

## 1. 版本基线与核对方法

| 对象 | 本计划采用的依据 |
|---|---|
| 运行依赖 | Python ≥3.11，基础安装命令为 `uv pip install "agentscope==2.0.13"`。服务、驱动及沙箱依赖按部署角色安装，所有 AgentScope extras 均锁定同一版本。[PyPI 发布包][pypi] |
| 文档 | 按官方中文索引覆盖 2.0.13 的 60 篇指南，包括入门、核心模块、服务端、FAQ 与迁移；另核对同版 OpenAPI。ReMe 作为可选记忆后端接入，独立产品文档不计入上述篇数。[版本首页][index] · [中文目录][catalog] · [OpenAPI][openapi] |
| 源码 | `v2.0.13` 对应 `2a736ad65c8be91f59717bb6093af0d8f7633a98`，PyPI wheel 的 SHA-256 为 `8de023d3b7f72a3900129a019b97c780834b964089b09f6163c03457d9d9231a`。实施与 CI 使用发布包；业务 Web UI 保留既有定制，只按需适配上游事件与接口变化。[固定源码][tag] · [官方装配示例][example] |
| 接口证据 | 在锁定环境安装指定版本及服务 extras，通过原生工厂导出 OpenAPI，得到 **97 个路径、124 个 HTTP 操作**。业务组合入口在此基础上保留原生契约、增加扩展路由，并从 schema 中移除已禁用的 SOP 与工作区文本编辑端点。端点是否可用取决于后端配置，例如 RAG 要提供管理器。[工厂参数][factory] · [OpenAPI][openapi] |

## 2. 核心能力与项目责任

| 需求 | 2.0.13 原生能力与语义 | 本项目的最小工作 |
|---|---|---|
| 身份与租户授权 | 服务资源按 `user_id` 归属。跨所有者共享提供 `ResourceAccessPolicyBase`、`READ/EDIT`，该版支持凭据、Agent、知识库。默认策略拒绝跨用户共享。HTTP 默认身份依赖读取 `X-User-ID`。 | 复用企业 SSO，把已经验证的身份映射为稳定、全局唯一的 owner ID；确有组织共享需求时将已有目录授权映射为 `ResourceRef`。沿用服务路由的所有权检查。[资源共享][sharing] · [身份依赖][identity-src] |
| Agent 版本发布 | 原生接口管理 Agent 配置、schema 和 agent_id。 | 用现有 Git 与 CI/CD 管理配置和扩展包。并行试用两个版本时创建独立 agent_id，旧会话继续使用其原始配置和工作区绑定。[Agent 路由][agent-router] |
| 聊天持久化 | Session、Msg、AgentState、输入队列与回复事件组成原生聊天协议。SessionConfig 保存 workspace_id，工作区后端保存文件。 | 客户端保留 agent_id、session_id；服务按已持久化的绑定打开文件环境。分别备份框架记录与工作区数据。[会话执行][chat-src] · [工作区解析][ws-resolve] |
| 故障恢复 | 普通输入持久化前可以安全重试；持久化后进程异常终止，框架报告失败，避免重复业务动作。 | 恢复会话和工作区后先核对已写产物与业务回执，再决定是否重试。RAG 索引另有重派机制，随知识库启用时验收。[输入队列][queue-src] · [索引容错][ragservice] |
| 工具确认 | 权限系统返回 ASK 时原生会话暂停，确认结果经同一 chat 接口继续。 | 工作台显示目标和参数；记录 owner、session_id、reply_id、tool_call_id、决定及脱敏回执；拒绝后检查文件或业务对象的原状态。[人机交互][hitl] |
| 成本与配额 | 模型返回 usage；`ReplyBudgetControlMiddleware` 跟踪单回复加权 token，跨 HITL 继续。达到阈值后提示模型收尾并约束工具选择，收尾仍可产生模型用量。聊天队列也有容量控制。 | 配置单回复预算、最大轮次及供应商配额，导出已有 usage。财务月度货币额度若有明确要求，接企业已有模型网关或费用服务。[回复预算实现][budget-src] · [模型用量结构][usage-src] |
| 审计与可观测性 | 工具内置检查、权限事件、对话历史以及 OpenTelemetry TracingMiddleware 可提供操作证据、调用关联和模型用量。会话 SSE 回放有缓冲边界。 | 复用企业日志与 OTel Collector，确定采集字段、脱敏和保存期限。合规要求的不可篡改留存由已有审计系统承接；SSE 游标和模型内部思考不作为审计档案。[工具检查][toolcheck] · [中间件][middleware] · [追踪实现][trace-src] |

## 3. 生产架构及状态归属

| 部署单元 | 职责与依赖 | 建议配置 |
|---|---|---|
| 官方 Web UI / 业务客户端 | 使用官方 schema 构建配置表单，调用 Agent、会话、聊天、SSE、知识库与工作区接口 | 试点使用标签中的示例 UI；企业前端按 OpenAPI 接入。对浏览器同时验证普通请求、流式订阅、文件下载的身份链路 |
| 企业入口 | 终止 TLS、企业登录、路由、限制允许的来源 | 可在 FastAPI 用 dependency override 替换 `get_current_user_id`。如选择受信网关注入身份，网关剥离外部同名头，后端仅接受网关身份 |
| Agent Service | `create_app(storage, message_bus, workspace_manager, ...)` 装配官方路由与运行时；原生 ChatService 执行 Agent | 单实例先验收功能。多实例共享后端及下载签名密钥，根据角色配置后台任务；分布式部署在该版文档有 WIP 标记 |
| 框架记录库 | 原生 StorageBase 实现持有凭据、Agent、Session、消息、状态、调度、团队、知识库等记录 | 试点可用 RedisStorage；若企业采用 PostgreSQL，选 AsyncSQLAlchemyStorage + asyncpg。企业表与核心表解耦，插件经公开 API 访问框架数据 |
| Redis 消息总线 | 持有会话执行锁、输入队列、唤醒与取消信号、收件箱和事件回放；可与 SQL 存储组合 | 本地单进程可用 InMemoryMessageBus。多实例统一使用 RedisMessageBus；配置持久化、高可用与内存容量，监控队列等待和回放窗口 |
| 工作区与外部资源 | WorkspaceManager 分配文件环境，关联 MCP 与 Skill，管理回收；模型与业务系统由服务中的 Agent/工具调用 | 按业务选 per_agent、per_session、per_user 和后端。多实例要能从不同节点重开同一工作区，验证共享卷或远端沙箱；主机本地目录仅用于单机 |
| 可选原生角色 | RAG 索引、渠道连接和 Cron 均有独立的运行职责。后台工具完成由消息总线唤醒会话 | 依业务启用。团队中的 worker 是成员 Agent；部署中拆出的索引或渠道进程各有专用入口。部署清单见第 7 节 |

**数据流**　用户通过已有身份系统登录 → 企业入口得到 owner ID → Agent Service 接收 `POST /chat/` → 原生输入队列和 WakeupDispatcher 触发会话 → ChatService 载入持久状态、绑定工作区并装配工具与中间件 → Agent 调用模型和工具 → 框架写回会话状态、广播事件 → 客户端从同一会话订阅并回读消息。[架构图](docs/architecture.html) · [官方服务架构][service] · [生命周期源码][lifespan]

### 3.1 一次带工作区的运行如何完成

以“读取业务输入、生成核对报告”为贯穿开发与上线的用例。输入文件预置在测试工作区，生产输入由已授权的数据源或业务连接器提供。每个受理的请求均能沿 owner → agent_id → session_id → workspace_id 查到运行记录与文件归属。

| 时点 | 原生机制 | 本项目交付 |
|---|---|---|
| 建立会话 | 创建 Session 时服务解析或分配 workspace_id，写入 SessionConfig。后续操作先按 owner、agent_id、session_id 读取会话，再打开已绑定的工作区 | 普通建会话请求省略 workspace_id，由服务分配。需要复用已有空间时，经企业入口验证授权和绑定策略后才接受显式绑定；已有会话恢复时沿用保存的 ID |
| 装配运行环境 | ChatService 获取 Workspace 实例，装配工作区内置工具、按 Agent 发现的 Skill、按 Agent 和 Session 发现的 MCP，并将 workspace 传作 Agent 的 offloader | 服务组合入口只注册业务扩展与默认资源。工作区文件工具使用 workspace backend；普通 Python 业务插件由服务进程执行，要操作工作区时显式使用已授权的后端，不能依赖进程 cwd |
| 推理与行动 | 普通会话完成模型推理、计划、工具选择和权限判断。需要确认时通过 SSE 展示，经原 chat 接口恢复；超过配置阈值时，Agent 触发上下文压缩或工具结果卸载 | 用固定输入验证“查询 → 计划 → 确认 → 执行 → 返回结果”；另设拒绝、中断与超长输出用例。用 trace 定位到同一会话、工具调用与模型用量 |
| 提交与交付 | 消息和 AgentState 由记录库持久化，工作区保存文件，消息总线通知客户端 | 报告先写入该会话的临时文件，完成后通过后端支持的原子发布或完成标记开放下载。最终消息给出相对路径、大小和摘要；中断时保留明确的未完成状态 |
| 重开与续用 | 客户端读历史并按 event_cursor 接回 SSE，工作区由 manager 按原绑定重新取得 | 用户用原会话追问报告内容，Agent 可回读先前产物及卸载文件。演练在 API 实例重建后完成；生产再验证跨节点重挂 |

直接使用 SDK 调试时，由调用者负责 `initialize()/close()` 或 `async with`，并向 Agent 配置 Toolkit 和 offloader。通过 Agent Service 部署时沿用服务和 manager 的生命周期，由 ChatService 完成装配。[运行工作区][ws-run] · [工具包装配源码][ws-toolkit] · [聊天装配源码][chat-src] · [绑定解析源码][ws-resolve]

### 3.2 后端与隔离粒度

| 使用环境 | 建议选择 | 文件持久化与上线条件 |
|---|---|---|
| 本地开发、可信单人联调 | LocalWorkspaceManager，显式选择 PER_AGENT，basedir 指向持久目录。裸 SDK 调试使用 LocalWorkspace(workdir=...) | 2.0.13 的本地 manager 按 workspace_id 缓存对象，实际目录由 basedir/agent_id 派生。同一 Agent 的不同逻辑绑定可能落入同一目录。开发时验证真实路径、工具读写与重开；PER_SESSION 参数本身不能提供宿主文件隔离 |
| 单机企业试点，有相互隔离的会话 | 优先验证原生 DockerWorkspaceManager + PER_SESSION，为各工作区保存持久挂载 | 新布局按 workspace_id 定位工作目录；升级已有部署时核对旧版按用户/Agent 的目录回退。禁用不必要的宿主挂载，配置独立存储和资源限制。必须以两个会话的真实挂载与可见产物验证隔离 |
| 多节点部署 | 已有 Kubernetes 时优先验证 K8sWorkspaceManager + PER_SESSION、持久 PVC；已有远端沙箱也可沿用其 manager | 核对每个 ID 的后端资源、卷挂载模式、密钥和回收选项。从另一 API 节点解析同一 ID，证明报告与卸载内容可读。Docker 方案若采用节点本地盘，需明确调度归属和节点丢失后的恢复方案 |

PER_AGENT 适合同一所有者有意共享资料的场景，PER_USER 的共享范围更大，只在明确业务需求下启用。生产租户边界由身份授权、独立的物理存储和执行环境共同落实。本期选定并验收一个生产后端即可，无需部署所有后端。[本地工作区][ws-run] · [隔离粒度][workspace] · [本地路径实现][ws-local-manager] · [Docker 目录解析][ws-docker-manager]

### 3.3 文件、资源和回收契约

| 数据 | 存储与访问 | 运维约定 |
|---|---|---|
| 会话记录与工作区绑定 | 框架记录库保存 SessionConfig.workspace_id、消息与 AgentState；Redis 总线承载队列与缓冲事件 | 备份包含记录库、绑定信息和匹配的工作区卷；恢复时抽查消息中的文件引用。发现存量绑定的卷丢失，应暂停该会话的写工具并报告存储异常 |
| MCP 与 Skill | 本地工作区维护 MCP 配置及技能目录。服务以 agent_id/session_id 发现对应 MCP，以 agent_id 发现 Skill，默认资源由 manager 播种 | 固定受信资源的来源与版本。测试默认资源装配、动态增删与重开后的行为；沙箱后端通过工作区内的 MCP 网关访问工具。含凭据的配置归入受限备份 |
| 卸载与媒体 | 压缩消息写入 `sessions/<session_id>/context.jsonl`；长工具输出写入同目录的 `tool_result-<id>.txt`；内联媒体按摘要保存在 `data/` | 分别测压缩与工具截断，再从返回引用读回原内容。按卷监控可用空间和文件数；媒体可能被多条消息引用，清理前核对引用和保留期限 |
| 业务产物 | 项目约定在 `artifacts/<session_id>/` 发布最终文件，项目保留原生工作区 API 路径，按已提交回执和会话签发短期下载 token，由原生 backend 提供内容 | 企业下载入口先校验身份、会话和允许导出的产物；只开放已完成的文件。网关清除外部身份头，下载使用受控身份或短期 token，副本共享签名密钥。框架的目录浏览、token 和 workdir 均不能替代底层文件权限；内部资源目录不进入业务导出清单 |
| 生命周期 | Local manager 在后续访问时按 TTL 淘汰缓存，close 释放有状态 MCP 等运行资源并保留本地目录。删除会话时服务尝试 purge_session；reset 会清除多类框架资源 | 停机/空闲走 close；业务删除先标记产物保留期限，再按 scope 清理。对清理失败做记录并重试。reset 限于明确要求恢复出厂状态的操作。远端沙箱关闭与卷删除策略按后端逐项验收 |

运行看板至少记录工作区创建/重挂耗时、活跃后端数、卷用量、卸载写入错误、产物下载结果和清理积压。工作区丢失、磁盘不足、工具超时与模型失败分别归因。值班人员应能用 session_id 定位工作区和对应卷，而无需读取用户文件内容。[工作区接口][ws-overview] · [卸载实现][ws-offload] · [关闭与重置][ws-close] · [会话清理][ws-purge]

### 3.4 工作区上线门槛

| 编号 | 验收操作 | 判定与留存证据 |
|---|---|---|
| W1 绑定及隔离 | 同一 Agent 建两个独立会话，再用另一 owner 建会话；记录各自的逻辑绑定、实际挂载与资源清单 | 生产 PER_SESSION 模式下各自的普通文件互不可见，其他 owner 无权读会话或签发下载。留存绑定及挂载标识。本地 PER_AGENT 用例单列，验证有意的共享 |
| W2 工具与资源 | 在会话中装配文件工具、一个受控 MCP 和一个 Skill，分别执行允许、拒绝、确认与移除 | 工具在目标后端读写，MCP 与 Skill 作用域符合约定。拒绝写入前后内容摘要一致，移除后重新装配不再提供相应资源 |
| W3 上下文卸载 | 用测试模型触发消息压缩和长结果截断，检查落盘引用与回读 | Agent 可回读原结果；不同会话的卸载记录可区分；用户历史与报告链接均可打开 |
| W4 产物交付 | 生成一份报告，签发下载 token，重建应用后重新签发并下载；生产另从不同副本下载 | 记录同一 workspace_id、文件长度与两次 SHA-256。未完成或无权导出的产物不可领取，过期 token 被拒 |
| W5 回收与灾障 | 驱逐空闲实例，模拟卷暂时不可用，再恢复卷；在测试空间执行会话删除 | 正常 close 后重挂原内容；持久卷丢失时不会将空目录当作成功恢复。删除按约定处理会话私有资源、共享数据及已归档业务产物 |
| W6 成本与容量 | 并发运行两个独立会话，模拟长工具、磁盘配额不足与请求中断 | 无串写，无半成品被标记为完成；单会话失败可定位、其他会话继续。试点报告记录冷启动/重挂 P95、每会话空间与回收时间，作为容量基线 |

## 4. 原生能力配置地图

本表用于决定每个业务包启用哪些能力。框架覆盖范围与首次上线顺序分开管理。

| 能力 | 实施入口 | 接入和验收 |
|---|---|---|
| 消息、事件与 Agent | Msg、AgentEvent、Agent、ReActConfig、Session | 首批启用文本会话、连续追问、工具结果、运行中输入与中断。业务客户端沿用服务的消息形状。[消息与事件][events] · [Agent 配置][config] |
| 模型与上下文 | Credential、模型卡、会话模型配置、ContextConfig | 选择企业允许的模型与备用模型，按模型卡渲染参数；配置压缩、工具结果截断与工作区卸载，测试长对话。Embedding、ASR、TTS 按应用启用。[模型][models] · [上下文][context] |
| Python 工具、MCP、Skill、Hub | Toolkit、extra_agent_tools、workspace、mcp_hubs、skill_hubs | 企业 HTTP 服务包装成 Python 工具或 MCP，操作说明作为 Skill；从 Hub 安装至资源库再关联工作区。按稳定业务 ID 和版本管理清单。[工具][tools] · [Hub][hub] |
| 权限与中间件 | PermissionContext、权限模式、规则、ToolBase、MiddlewareBase | 只读查询与修改动作给出不同权限判定。分别验收允许、拒绝、ASK、撤权；内置回复预算、模型路由及追踪按配置装配。[权限系统][permission] · [中间件][middleware] |
| 任务计划与协作 | 计划工具、GoalPipeline、TeamPipeline、服务端团队 | 首期用原生计划工具表达多步任务，仍在普通会话内执行和确认。团队协作与实验性流水线随业务需要独立验证。[计划][plan] · [流水线][pipelines] · [服务团队][team] |
| RAG 与记忆 | knowledge_base_manager、blob_store、parser/chunker、索引 worker、记忆中间件 | 知识库负责文档摄取和检索，长期记忆按用户允许的作用域配置。可选工作区文件记忆、ReMe 或 Mem0。需文档级 ACL 时，先验证所选检索与数据源的授权语义。[RAG 服务][ragservice] · [长期记忆][memory] |
| 工作区与沙箱 | 原生 WorkspaceManager 与 IsolationPolicy | 开发使用隔离测试目录；生产选择 Docker、Kubernetes 或已有远端沙箱服务，按工作区验证文件、MCP、Skill 可见性和回收。共享 Agent 的跨会话记忆需要有意选择隔离粒度。[工作区管理][workspace] |
| 渠道、A2A、实时语音、终端 | ChannelBase、渠道绑定与路由、A2AAgent、WebRTC 会话、Console/TUI | 内部沟通场景接飞书或钉钉，验证用户/群组与会话归属；远端 Agent 通过 A2A 客户端接入。语音按实验能力单独灰度，终端用于开发验收。[渠道路由][channel] · [A2A][a2a] · [实时语音][voice] · [终端][console] |

## 5. 客户端如何接入同一套服务

| 操作 | 原生入口 | 实施细节 |
|---|---|---|
| 配置凭据、Agent 和 Session | `GET /credential/schemas`、`POST /credential/`、`GET /agent/schema/v2`、`POST /agent/`、`POST /sessions/` | 保存原生 agent_id、session_id；模型及凭据按会话配置。企业身份由服务依赖解析 |
| 提交与订阅 | `POST /chat/`、`GET /sessions/{session_id}/stream` | 提交体含 agent_id、session_id、input。普通消息应答为 queued 并返回 queue_item_id；SSE 单独订阅并传 agent_id。UI 使用已接受、等待确认、完成及错误等真实状态 |
| 排队、回放及中断 | `GET /chat/queue`、`GET /sessions/{session_id}/messages`、`GET /sessions/{session_id}/status`、`POST /sessions/{session_id}/interrupt` | 同会话普通输入 FIFO。刷新先取历史和 event_cursor，再以 `stream?agent_id=…&after=…` 衔接回放与实时流；处理空游标。中断、状态与历史按 OpenAPI 传 agent_id |
| 工具需要确认或外部执行 | 同一 `POST /chat/` | 读取 RequireUserConfirmEvent 或 RequireExternalExecutionEvent，再把匹配的 UserConfirmResultEvent 或 ExternalExecutionResultEvent 作为 input 回送；保留 reply_id 和原始工具调用关联 |
| 工作区资源与产物 | `GET /workspace/status`、`GET /workspace/directories`、`POST /workspace/files/download-token`、`GET /workspace/files` | 使用 agent_id、session_id 解析原绑定；签发与下载使用同一文件路径。对外开放的文件范围、身份和挂载边界见 §3.3。[工作区路由][ws-http] |
| 知识库、调度与后台任务 | `/knowledge_bases/`、`/schedule/`、`/background-tasks` | 客户端按原生资源 ID 浏览文档、进度、计划任务或长工具状态；分页、过滤及可用方法以规范为准 |

**首条业务验收用例（示例）**　员工在一个会话中查询工单 → 请求更新工单 → 写工具按规则返回 ASK → 员工核对目标、字段与新值后确认 → 工具调用已有业务 API 并返回单号 → 刷新页面仍能看到结果。拒绝时业务系统应无变更。工单连接器将业务操作号传给有幂等支持的下游；请求已送达但响应丢失时按该号查单。若下游无查单能力，向用户展示“需核实”，再次提交前由业务人员确认。此逻辑封装在该连接器中。[原生聊天路由][chat-router] · [会话路由][session-router] · [OpenAPI][openapi]

## 6. 独立扩展项目与装配方式

当前工程使用独立 Python 包和依赖锁。服务由 `src/super_agent/app.py` 装配；`settings.py` 管理配置；`identity.py` 与 `boundary.py` 接入身份、资源共享与入口策略；`workspaces.py` 装配和验证工作区；`plugins.py`、`records.py`、`exports.py` 实现业务操作与产物交付；包内 `templates/` 和 `skills/` 随 wheel 发布。项目根目录的 `web_ui/` 是官方 Web UI 的完整副本，本地浏览器验收从该目录启动。验收入口为 `super_agent.demo`，自动化回归位于 `tests/`，部署清单位于 `deploy/`。

**安装步骤**（在本项目独立环境中执行）

```bash
uv venv --python 3.11
source .venv/bin/activate
uv pip install "agentscope==2.0.13"
uv pip install "agentscope[service,storage-sql,storage-redis]==2.0.13" asyncpg
python -c 'from importlib.metadata import version; print(version("agentscope"))'
```

基础安装与项目选装项使用同一个 wheel。上例对应 PostgreSQL + Redis；本地 SQLite 验证再装 aiosqlite。对象存储、向量库、IM、沙箱按实际启用的 `pyproject.toml` extras 加入锁文件。完整上游示例涉及可选集成，直接运行示例时须满足其导入依赖。生产按角色锁定解析后的依赖和镜像。[发布依赖定义][metadata] · [同版完整示例][example]

**项目入口**　使用 `uv sync --frozen --python 3.11` 还原锁定环境，执行 `uv run python -m super_agent.demo` 即可通过本机 HTTP 验收。日常启动使用 `uv run uvicorn super_agent.app:build_app --factory --host 127.0.0.1 --port 8000 --no-proxy-headers --no-access-log`。开发环境默认采用 SQLite、进程内消息总线与 LocalWorkspaceManager；生产配置切换为 PostgreSQL、Redis 与隔离沙箱。[运行手册](README.md) · [官方快速装配][service]

| 需要增加的能力 | 公开扩展点 | 交付契约 |
|---|---|---|
| 企业身份 | `app.dependency_overrides[agentscope.app.deps.get_current_user_id]` | 用户请求与 SSE 验证同一身份；双租户即使 subject 名相同也不会映射到同一 owner。健康探针按服务要求提供受控身份 |
| 部门共享 | `resource_access_policy=` | 实现异步 list_accessible，必要时实现 can_edit，返回带原 owner 的引用。测试只读者可用但不可改，EDIT 可修改，凭据对共享用户脱敏 |
| 业务工具 | `extra_agent_tools(user_id, agent_id, session_id)` | 异步工厂返回 ToolBase 列表。工具定义参数 schema、读写属性、权限检查、错误与结构化结果；插件限制自己能访问的对象，业务系统仍检验真实调用主体 |
| 预算、追踪、上下文 | `extra_agent_middlewares(user_id, agent_id, session_id[, workspace])` | 返回 MiddlewareBase 列表，按需组合内置实现。按租户读取配置；会话级状态使用框架状态或绑定工作区，避免进程全局共享可变上下文 |
| 团队、知识、渠道 | `custom_subagent_templates`、`knowledge_base_manager`、`mcp_hubs/skill_hubs`、`channels` | 启用时提供对应资源和凭据，遵循其生命周期。自定义渠道继承 ChannelBase，新工具或渠道通过装配注册。核心服务可直接升级到经验证的新版本 |

新增一个业务模块的完成条件是：单独安装插件 → 在组合入口注册 → 使用原生 Session 与 UI 触发 → 允许/拒绝和跨 owner 用例通过 → 同一部署中的其他 Agent 可以继续使用原配置。项目代码仅从公开包导入，文中的私有文件链接用于解释行为。[工厂签名][factory] · [异步工厂类型][types-src]

**2.0.13 安全与兼容补充**　组合入口把 `allowed_stdio_commands` 同时用于原生直接注册和项目自定义 from-library 路由，默认空列表禁止新增 stdio MCP。`BoundWorkspaces` 在原生整轮租约内执行卷标记校验，并在每次装配时按 `trusted_mcp_annotations` 重新设置客户端标注信任。上游新增的工作区 text/edit API 在边界和 OpenAPI 中同时关闭，保持工具审批与报告交付契约。普通对话的 `length` 终止标记为部分完成；验收任务仍使用原有有界续跑。该租约不是跨 manager 实例的分布式锁，双副本和真实 K8s 仍是上线实测门槛。

## 7. 从单实例到多实例的部署计划

1. **开发与功能试点**。本地或内网启动服务、Redis 与示例 UI，使用测试账号与业务测试端点。建立 Agent 和会话，完成首条工具交互。内网试点开始前替换身份依赖；用 allowlist 配置前端来源。
2. **生产持久化**。建议以 PostgreSQL 保存框架记录，Redis 提供生产总线，两者均做备份与恢复演练。使用 AsyncSQLAlchemyStorage 时，独占迁移作业以 `create_tables=False, auto_migrate=True` 进入并关闭存储生命周期；服务副本使用 `create_tables=False, auto_migrate=False`。选择 RedisStorage 时按企业 Redis 的持久化和恢复目标验证。框架支持的两个记录库任选一个。[SQL 存储实现][sql-src]
3. **共享运行环境**。先启两个 API 副本，共享总线、记录库、工作区绑定和 `download_secret`。在不同副本提交、订阅、确认、下载与中断，实测流式代理超时和缓冲。为不同环境划分数据库或 key 空间，运行时凭据从受控配置注入，限制原生凭据存储和备份的读取权限。
4. **明确后台角色所有者**。同一部署仅一个进程设置 `enable_scheduler=True`，其余关闭；单副本调度角色滚动时避免新旧重叠。启用渠道时独立运行官方 `run_channel_worker`，API 设 `enable_channel_worker=False`；渠道的连接数按平台特性配置。需要索引扩容时，API 设 `enable_index_worker=False`，配置 `AGENTSCOPE_WORKER_BOOTSTRAP=包.模块:工厂`，以 `python -m agentscope.app.rag.index_worker` 启动。参与者连接同一套后端、BlobStore 与向量库。索引 sweeper 留在原生 API 生命周期中。[调度器][scheduler-src] · [渠道进程][channel-worker] · [索引进程][index-worker]
5. **观测、发布与回退**。按服务版本、模型和工具监控接单延迟、队列等待、首 token、工具成功率、确认等待与 token 用量，用会话标识关联 trace。Collector 只允许已批准的字段出域。先在测试库副本验证迁移，再灰度镜像与扩展包；回退新流量到旧镜像及兼容的 Agent 配置，保留待批会话与业务回执。升级前用旧会话、卸载引用与已有产物演练重新挂载，回退后验证旧文件仍可读。

## 8. 实施排期与可验收交付

按 **1 名平台后端、1 名业务集成工程师、共享 SRE 与业务验收人**估算。优先验证一个身份源、一个模型和一组业务工具；其余原生能力可以并行试配。下列为建议工期，取决于企业环境和业务 API 的可用时间。

| 阶段 | 工作项与交付 | 退出条件 |
|---|---|---|
| 第 1 周 · 本地闭环 | 平台装配 2.0.13 服务、LocalWorkspaceManager、可持久化 basedir 和会话记录库；集成工程师接入测试模型与报告工具 | 建会话、读输入、写产物、订阅 SSE、按 token 下载；重建应用后下载摘要相同。记录 session_id、workspace_id、实际目录及耗时 |
| 第 2 周 · 资源与身份 | 接入企业 SSO；配好工具、MCP、Skill 与上下文卸载；用测试工具验证权限和业务回执 | 两个身份归属正确；插件能在指定作用域增删；长输出可回读；拒绝写入时文件内容不变；批准后下载正确产物 |
| 第 3 周 · 生产工作区 | SRE 与平台选择生产后端、隔离粒度和卷策略，配置双 API、下载签名、容量告警及备份；演练回收与重挂 | §3.4 的 W1–W6 全部通过。已保留会话可从另一 API 副本继续使用；重挂失败可定位、可恢复；单会话故障不影响其他会话 |
| 第 4 周 · 试点与移交 | 一个业务组试用；完成容量压测、带文件的升级回滚、旧会话恢复和第二工具接入 | 业务方签收任务与产物；平台/SRE 签收隔离、工作区恢复时长和残留资源清单。以同一组用例验收后续工作区后端 |
| 可选能力批次 | 文档问答开 RAG、索引和共享策略；协作开团队与模板；IM/语音开渠道或 WebRTC | 每个能力单独走数据归属、权限、成本、故障和运维验收。实验功能单独记录可接受限制和回退入口 |

## 9. 上线验收与实际验证范围

| 场景 | 实验 | 通过条件 |
|---|---|---|
| 身份和资源共享 | 两组织成员创建同名 Agent；对方访问会话、Agent、凭据和知识库；授予和撤回 READ/EDIT | 默认隔离，分享后只获得声明的资源和权限；撤回后重新访问被拒；共享凭据无法读到密钥 |
| 会话、队列与 SSE | 同一会话连续提交两条输入，另一会话并行；断线后以 messages + event_cursor 恢复 | 同会话保持 FIFO，其他会话可运行；历史与缓冲区事件正确衔接，前端无重复最终消息 |
| 工具与审批 | 只读查询、写入获准/拒绝、确认中刷新、已交付响应丢失、用户中断 | 工具确认恢复到原调用；拒批不产生业务变更；已写入可查原回执；工具授权经原会话继续 |
| 灾障语义 | 普通输入落库前后分别重启 API；工作区卷不可用时打开存量会话，再恢复挂载 | 区分安全重试与终止失败。挂载失败应可观测，阻止向空目录继续写入；恢复后用旧 workspace_id、历史引用和产物摘要确认正确重挂 |
| 部署与性能 | 跨 API 副本测试中断、下载和确认，触发 Cron；用模拟模型和真实模型分别压测 | 无重复定时触发；下载签名跨副本有效；记录提交、排队、首 token、模型和工具各自 P95。发布前由业务与 SRE 按实际峰值签收容量 |
| 模型费用与审计 | 触发单回复预算，核对模型 usage；查看 trace、日志及审批证据，核验敏感字段 | 预算按已配置的权重收尾；usage 来源可追踪；外部日志无密钥。若承诺租户月度硬额度，另以现有模型网关的并发用例验收 |
| 升级与业务质量 | 用脱敏业务样本比较新旧 Agent 配置与插件，恢复一次备份并从旧配置发起新会话 | 旧消息与结果可读，关键任务、权限和工具回执通过；记录失败样例、模型、配置提交和回滚目标 |

**2.0.12 历史工作区专项验证（2026-11-23）**　在发布包上运行 36 项工作区相关用例，覆盖本地卸载、与 Agent 的装配、MCP 作用域、Skill、manager 和下载 token，全部通过。此外，在 SQLite + 内存总线 + LocalWorkspaceManager 的本地 HTTP 冒烟中，通过工作区 backend 写入测试报告，按原生接口签发 token 并下载；关闭应用、重新创建 app 与 manager 后，用原会话重新签发并下载。两次 workspace_id 与内容摘要一致。该冒烟验证本地持久化与下载；真实模型参与的整轮工具执行、Docker/K8s 物理隔离及跨节点重挂按 W1–W6 在部署环境验收。

**2.0.12 历史原生服务基线验证（2026-11-23）**　在隔离环境用 PyPI 安装了 2.0.12。用原生工厂、SQLite 记录库与内存总线运行本地 HTTP 冒烟，验证健康检查、创建 Agent/Session、两个 owner 的 Agent 列表隔离，以及应用关闭重建后读取同一会话状态。已核对官方 OpenAPI 的路径和方法，并使用发布包运行对应标签的 9 组上游用例，共 106 项通过，覆盖会话锁、SSE 回放、资源共享、工具确认、回复预算、Cron 和输入队列恢复等能力。相关测试使用内存或模拟 Redis 等测试后端。真实企业 SSO、生产 PostgreSQL/Redis 集群、多节点故障、外部模型质量与业务系统回执属于上述上线验收范围。

**2.0.13 升级验证（2026-12-09）**　锁定环境的全量 Python 回归为 65 项通过、1 项跳过，新增用例覆盖直接与资源库 stdio 白名单、原生租约持有与异常释放、MCP 标注信任、编辑 API 和 OpenAPI 双重关闭、会话索引迁移，以及 length 截断的部分交付和工具副作用阻断。源码环境与独立安装构建 wheel 的环境均完成真实 HTTP 验收，覆盖排队、SSE、工具确认、暂停后重启、下载、消息回执和快照恢复。完整 Playwright 浏览器验收通过连接、会话与审批、管理页面、移动端和下载流程。前端构建通过；真实外部模型、生产 PostgreSQL/Redis 集群和 K8s 跨节点回收仍需按部署环境验收。

## 10. 交付判断

试点签收依据为§3.4 的工作区验收和第 9 节的运行验收同时通过。交付物包括原生服务装配、企业工具和策略、选定后端的挂载与回收配置，以及一次可复查的“确认 → 写入 → 下载 → 服务重建 → 再次下载”记录。

[index]: https://docs.agentscope.io/zh/versions/2.0.13
[tag]: https://github.com/agentscope-ai/agentscope/tree/2a736ad65c8be91f59717bb6093af0d8f7633a98
[pypi]: https://pypi.org/project/agentscope/2.0.13/
[catalog]: https://docs.agentscope.io/_llms/zh/agent-scope.txt
[openapi]: https://docs.agentscope.io/zh/versions/2.0.13/deploy/openapi.json
[service]: https://docs.agentscope.io/zh/versions/2.0.13/deploy/agent-service
[sharing]: https://docs.agentscope.io/zh/versions/2.0.13/deploy/sharing
[ragservice]: https://docs.agentscope.io/zh/versions/2.0.13/deploy/rag
[hub]: https://docs.agentscope.io/zh/versions/2.0.13/deploy/hub/overview
[team]: https://docs.agentscope.io/zh/versions/2.0.13/deploy/agent-team
[workspace]: https://docs.agentscope.io/zh/versions/2.0.13/deploy/workspace-manager
[channel]: https://docs.agentscope.io/zh/versions/2.0.13/deploy/channel/routing
[hitl]: https://docs.agentscope.io/zh/versions/2.0.13/building-blocks/agent/human-in-the-loop
[toolcheck]: https://docs.agentscope.io/zh/versions/2.0.13/building-blocks/permission-system/tool-check
[middleware]: https://docs.agentscope.io/zh/versions/2.0.13/building-blocks/middleware
[events]: https://docs.agentscope.io/zh/versions/2.0.13/building-blocks/message-and-event
[config]: https://docs.agentscope.io/zh/versions/2.0.13/building-blocks/agent/configure-agent
[models]: https://docs.agentscope.io/zh/versions/2.0.13/building-blocks/model/overview
[context]: https://docs.agentscope.io/zh/versions/2.0.13/building-blocks/context/overview
[tools]: https://docs.agentscope.io/zh/versions/2.0.13/building-blocks/tool/overview
[permission]: https://docs.agentscope.io/zh/versions/2.0.13/building-blocks/permission-system/overview
[plan]: https://docs.agentscope.io/zh/versions/2.0.13/building-blocks/plan
[pipelines]: https://docs.agentscope.io/zh/versions/2.0.13/building-blocks/pipeline/overview
[memory]: https://docs.agentscope.io/zh/versions/2.0.13/building-blocks/long-term-memory
[a2a]: https://docs.agentscope.io/zh/versions/2.0.13/building-blocks/a2a
[voice]: https://docs.agentscope.io/zh/versions/2.0.13/building-blocks/realtime/overview
[console]: https://docs.agentscope.io/zh/versions/2.0.13/building-blocks/console
[example]: https://github.com/agentscope-ai/agentscope/blob/2a736ad65c8be91f59717bb6093af0d8f7633a98/examples/agent_service/main.py
[metadata]: https://github.com/agentscope-ai/agentscope/blob/2a736ad65c8be91f59717bb6093af0d8f7633a98/pyproject.toml
[factory]: https://github.com/agentscope-ai/agentscope/blob/2a736ad65c8be91f59717bb6093af0d8f7633a98/src/agentscope/app/_app.py#L116
[identity-src]: https://github.com/agentscope-ai/agentscope/blob/2a736ad65c8be91f59717bb6093af0d8f7633a98/src/agentscope/app/deps.py#L35
[agent-router]: https://github.com/agentscope-ai/agentscope/blob/2a736ad65c8be91f59717bb6093af0d8f7633a98/src/agentscope/app/_router/_agent.py
[chat-src]: https://github.com/agentscope-ai/agentscope/blob/2a736ad65c8be91f59717bb6093af0d8f7633a98/src/agentscope/app/_service/_chat.py
[queue-src]: https://github.com/agentscope-ai/agentscope/blob/2a736ad65c8be91f59717bb6093af0d8f7633a98/src/agentscope/app/_manager/_chat_input_queue.py#L369-L382
[lifespan]: https://github.com/agentscope-ai/agentscope/blob/2a736ad65c8be91f59717bb6093af0d8f7633a98/src/agentscope/app/_lifespan.py
[chat-router]: https://github.com/agentscope-ai/agentscope/blob/2a736ad65c8be91f59717bb6093af0d8f7633a98/src/agentscope/app/_router/_chat.py#L410
[session-router]: https://github.com/agentscope-ai/agentscope/blob/2a736ad65c8be91f59717bb6093af0d8f7633a98/src/agentscope/app/_router/_session.py#L842
[types-src]: https://github.com/agentscope-ai/agentscope/blob/2a736ad65c8be91f59717bb6093af0d8f7633a98/src/agentscope/app/_types.py#L46-L65
[sql-src]: https://github.com/agentscope-ai/agentscope/blob/2a736ad65c8be91f59717bb6093af0d8f7633a98/src/agentscope/app/storage/_sql/_storage.py#L115-L151
[scheduler-src]: https://github.com/agentscope-ai/agentscope/blob/2a736ad65c8be91f59717bb6093af0d8f7633a98/src/agentscope/app/_manager/_scheduler/_scheduler_manager.py
[channel-worker]: https://github.com/agentscope-ai/agentscope/blob/2a736ad65c8be91f59717bb6093af0d8f7633a98/src/agentscope/app/channel/worker/__init__.py
[index-worker]: https://github.com/agentscope-ai/agentscope/blob/2a736ad65c8be91f59717bb6093af0d8f7633a98/src/agentscope/app/rag/index_worker/__main__.py
[budget-src]: https://github.com/agentscope-ai/agentscope/blob/2a736ad65c8be91f59717bb6093af0d8f7633a98/src/agentscope/middleware/_budget.py#L66-L89
[usage-src]: https://github.com/agentscope-ai/agentscope/blob/2a736ad65c8be91f59717bb6093af0d8f7633a98/src/agentscope/model/_model_usage.py
[trace-src]: https://github.com/agentscope-ai/agentscope/blob/2a736ad65c8be91f59717bb6093af0d8f7633a98/src/agentscope/middleware/_tracing/_trace.py#L117
[ws-run]: https://docs.agentscope.io/zh/versions/2.0.13/building-blocks/workspace/run-workspace#本地
[ws-overview]: https://docs.agentscope.io/zh/versions/2.0.13/building-blocks/workspace/overview
[ws-local-manager]: https://github.com/agentscope-ai/agentscope/blob/2a736ad65c8be91f59717bb6093af0d8f7633a98/src/agentscope/app/workspace_manager/_local_workspace_manager.py#L129
[ws-docker-manager]: https://github.com/agentscope-ai/agentscope/blob/2a736ad65c8be91f59717bb6093af0d8f7633a98/src/agentscope/app/workspace_manager/_docker_workspace_manager.py#L180
[ws-toolkit]: https://github.com/agentscope-ai/agentscope/blob/2a736ad65c8be91f59717bb6093af0d8f7633a98/src/agentscope/app/_service/_toolkit.py#L311
[ws-resolve]: https://github.com/agentscope-ai/agentscope/blob/2a736ad65c8be91f59717bb6093af0d8f7633a98/src/agentscope/app/_service/_workspace.py#L275
[ws-close]: https://github.com/agentscope-ai/agentscope/blob/2a736ad65c8be91f59717bb6093af0d8f7633a98/src/agentscope/workspace/_local_workspace.py#L417
[ws-purge]: https://github.com/agentscope-ai/agentscope/blob/2a736ad65c8be91f59717bb6093af0d8f7633a98/src/agentscope/app/_service/_session.py#L406
[ws-http]: https://github.com/agentscope-ai/agentscope/blob/2a736ad65c8be91f59717bb6093af0d8f7633a98/src/agentscope/app/_router/_workspace.py#L468
[ws-offload]: https://github.com/agentscope-ai/agentscope/blob/2a736ad65c8be91f59717bb6093af0d8f7633a98/src/agentscope/workspace/_base.py#L1052
