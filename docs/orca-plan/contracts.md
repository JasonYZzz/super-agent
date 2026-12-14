# 跨阶段实现约定

[返回总计划](../orca-bot-group-implementation-plan.md) · 以下为分阶段目标契约。P0 实际边界以[实施记录](p0-results.md)和服务 OpenAPI 为准。

**P0 协议 1。** 群与主房间同 ID，任期即隔离的逻辑会话。只复用 AgentScope 角色与模型适配器，不创建原生个人会话，也不挂载私人工作目录。发帖回执为 `post_id`、`seq`、`operations`，状态从时间线读取。事件为 `membership.changed`、`post.created`、`room.stopped` 和 `turn.<state>`。投递记录与队列共表。S05 增加 `/workbench/group-search`、`/workbench/group-actions`、`/workbench/group-deliveries` 及房间内的交付已读接口。公开群回合仍不挂载个人工作区。

**P1 扩展。** 群表版本为 2，`group_protocol` 保持 1。`GET /workbench/capabilities` 增加 `collaboration=1` 和 `relay`、`assignments`、`code`。话题是带 `parent` 的独立房间。交接共用根帖，回合通过 `source` 指向上游操作，汇总通过 `selected` 指向答复版本。新增事件包括 `topic.created`、`relay.changed`、`summary.changed`、`item.changed`。主聊用 POST 创建或获取。交办使用持久意图及私有 CoreRun，事项版本与执行版本分别校验。详见 [P1 实际行为](p1-results.md)。其余章节为目标设计。

**P2 扩展。** 群表版本 3。群协议 1 和 `collaboration=1` 保持兼容。能力响应增加 `extensions`。授权对象使用 `link` 的稳定 ID 和版本，触发、投递与回传使用 `exchange`，最小审计使用 `audit`。新增事件 `link.changed` 和 `exchange.changed`。管理走 `/workbench/links`，访客通过 `/workbench/invitations` 获取授权投影。渠道网关和设备轮询独立运行。见 [P2 协议和限制](p2-results.md)。

## 1. 三种工作入口并存

| 入口 | 谁决定执行者 | 状态依据 | 继续原工作的方式 |
|---|---|---|---|
| 现有单聊和 Team | 原生 AgentScope、负责人及 TeamSay | 原生会话、消息、审批 | 继续原会话，不迁移 |
| 新群讨论 | 群服务将帖子解析成零至多个成员回合 | 群帖子、回合和公开事件，原生记录提供执行回执 | 新消息新建帖子，回复可关联父帖，接力继承根帖 |
| 正式委托 | 用户明确选择负责人和公开材料 | Run 负责执行、审批和交付，事项记录负责归属 | 对活跃 Run 补充，对已完成成果发起修订，改派保留旧版本 |

默认回复者不拥有额外审批权。`reply_to` 在现有委托入口仍表示补充指定 Run。普通群回合不批量写入任务中心，用户交办、显式跟踪或需要人处理时再产生相应的事项或待办视图。旧版双角色评审的 [team_runs.py](../../src/super_agent/team_runs.py) 仅维护存量恢复。

### 接入检查表

- [app.py](../../src/super_agent/app.py) 负责服务生命周期、原生应用、中间件和 OpenAPI。现有 ContextEngine 只在通用助手且开关开启时安装。群成员首版复用框架压缩，群历史独立限量。扩展 ContextEngine 前用同一组测试对照并保证只有一个压缩写入者。
- [assistant_workspace.py](../../src/super_agent/assistant_workspace.py) 复用角色查询、凭证检查和建会话逻辑。群会话不绑定原生 team_id。应给群内专用会话建立持久归属，禁用自由建队、邀请和 TeamSay 的旁路。会话列表、搜索和最近打开回退都要识别该归属。
- [permissions.py](../../src/super_agent/permissions.py)、[boundary.py](../../src/super_agent/boundary.py) 检查真实会话及待批准参数。外层 API、内部投递、恢复任务和插件回调均须执行同一范围校验。仅隐藏 UI 不能拦截其他调用路径。
- [runs.py](../../src/super_agent/runs.py)、[run_store.py](../../src/super_agent/run_store.py)、[run_api.py](../../src/super_agent/run_api.py) 保留原有会话式团队委托的负责人限制与 active_session 唯一约束。群内交办创建独立执行会话，检查 /runs 和 /assistant/messages 两条入口。禁止客户端把任意 session_id 声明成合法群来源。
- [records.py](../../src/super_agent/records.py) 和 [migrate.py](../../src/super_agent/migrate.py) 管理 Harness 扩展表。原生表继续由 AgentScope 管理。新增表须加入同一 metadata，已有表新增列、索引或数据修正写显式版本迁移并验证重复运行。
- [useHarnessCapabilities.ts](../../web_ui/frontend/src/hooks/useHarnessCapabilities.ts) 只读服务支持的协议。按账户启用范围另走鉴权接口，禁止把用户权限写进全局缓存的 OpenAPI。

## 2. 建议记录及约束

所有记录具备直接或可强制校验的 owner、创建时间及来源。跨表关联校验归属一致。原生 session_id 与 agent_id 保持原类型。采用增量扩展表，字段名在 S01 锁定。

| 起始阶段 | 建议记录 | 关键数据与约束 |
|---|---|---|
| S01 | bot_group、group_member | 群 ID、名称、目标、版本、回复策略、默认本机成员、归档时间、顺序。成员有稳定 Bot ID、展示名快照、成员任期 ID、加入退出时间。每 Bot 同群只能有一个有效任期 |
| S01 | group_room、room_member | 群内唯一主讨论区，后续话题各自有 room_id。房间维护帖子和事件计数器。每个有效任期在每个房间对应唯一原生会话、工作区绑定、停止截止线、已处理历史游标。重新加入生成新任期 |
| S01 | group_command | 唯一键为账户、操作类型、客户端请求号。指纹覆盖资源路径、预期版本、规范化正文、提及、附件内容标识及顺序。保存结果 ID。先验权再查重，同号同体返回原结果，同号异体返回 409 |
| S03 | group_post、group_asset | 房间内帖子序号唯一。保存作者类型和 ID、正文、来源、父帖、根帖、根序号、路由版本、收件人快照和附件引用。附件按内容摘要、版本及授权绑定，不保存永久下载地址 |
| S03 | group_turn | operation_id 唯一，记录成员任期、原生会话、输入 ID、回复 ID、来源回合、根帖、状态、版本、上下文引用、尝试和结果摘要。首发按帖子和任期唯一，交接按源回合和目标任期唯一。人工重试保留独立尝试链 |
| S03 | group_dispatch、group_event | 每项待投递操作有唯一键、下次检查时间、租约、代次、回执摘要。公开事件按房间内 event_seq 单调递增并唯一，关联帖子及回合。状态与公开事件同事务 |
| S04–S05 | room_read、group_action | 用户阅读游标按房间保存，只向前推进。待办索引指向真实会话、回复、调用标识与参数摘要，具体参数仅由有权者读取，原生审批记录是最终依据 |
| S06 | peer_request、root_budget | 交接类型、期待答复、根请求、发起与接收任期、截止、回执、跟进关联。根帖额度跨重启累计，每次自动派发前原子预留 |
| S07–S09 | bot_profile、work_item、item_run、memory_revision | 每位 Bot 的配置版本和主聊引用。事项保存来源、当前责任人和版本，保留历次 Run、交付与改派关系。记忆变更保留来源、前后版本、审批与恢复记录 |
| S10–S13 | automation_target、grant、source_delivery、remote_ask | 触发实例、授权版本、来源身份、目标、结果回传、远程设备和问题 ID。共享与渠道授权分开，凭据只存受管引用 |

索引先覆盖群列表、房间倒序翻页、原帖下回复、会话反查、按时间领取待执行项和未处理事项。使用数据库唯一约束及条件更新保证多实例一致性。SQLite 用短写事务和版本条件，PostgreSQL 可用行锁领取。锁顺序统一为群、房间、成员、回合。事务内不调用模型、容器、文件服务或远程 API。

## 3. API 与事件

以下均为拟新增接口。写请求携带 request_id，涉及配置或目标变化的请求携带预期版本。身份由服务读取。返回结构化错误码与可本地化参数，前端按错误码处理。

| 阶段 | 方法及路径 | 最少契约 |
|---|---|---|
| S01 | GET /workbench/capabilities | 当前账户有效功能、限制、只读状态、协议版本。服务不支持时继续旧体验 |
| S02 | GET、POST /workbench/groups，GET、PATCH、DELETE /workbench/groups/{gid} | 详情含主讨论区、成员、策略、版本、可执行动作。编辑提交成员完整目标列表。删除先归档，永久清理另走保留流程 |
| S03 | POST /workbench/rooms/{rid}/preview、/posts | 相同的路由输入。预览返回目标及原因、警告和路由摘要，无执行副作用。发送返回 post_id、序号、root_id、各 operation_id 与状态 |
| S03–S05 | POST /workbench/rooms/{rid}/assets，GET /workbench/rooms/{rid}/assets/{aid} | 文件先入暂存区，绑定帖子后按访问权下载。下载重新验权，过期或失权时拒绝 |
| S04 | POST /workbench/rooms/{rid}/stop，POST /workbench/turns/{op}/retry、/resolve、/answer | 停止可指定成员任期。重试要求上一尝试有可靠终态。对账必须附证据。审批和提问回复绑定真实调用 |
| S05 | GET /workbench/rooms/{rid}/posts、/events，POST /workbench/rooms/{rid}/read | 首屏快照附事件水位，按 before_seq 向前翻页。事件按 after 或 Last-Event-ID 恢复。已读含可见水位 |
| S06 | POST /workbench/groups/{gid}/rooms，PATCH /workbench/rooms/{rid}，POST /workbench/posts/{pid}/summary、/continue | 新建、命名、关闭话题。汇总要求目标、等待集合和缺失策略。继续明确增加多少额度 |
| S07–S09 | GET、PATCH /workbench/bots/{aid}，POST /workbench/bots/{aid}/home，POST /workbench/posts/{pid}/assign，PATCH /workbench/items/{id} | 返回生效配置和来源、事项与分组数量。交办明确选定材料、执行人、要求。事项改派带版本。Run 修订沿用既有接口并校验来源 |
| S10–S13 | 在已有日程、渠道和资源接口外增加群目标、授权、来源回传、配对问答适配 | 外部事件去重，受众与出站内容核对，远程协议能力协商。逐模块形成请求、响应与错误样例后再打开对应开关 |

示例为群已设置全员回复时的显式点名。ID 为缩写，实际用受校验的稳定标识。预览和发送都提交正文与提及，发送另带请求号和预览摘要。

```json
{
  "request_id": "141321d0-664b-4efb-9656-6027667375f0",
  "group_revision": 7,
  "text": "@研究员，核实本周数据",
  "mentions": [{"start": 0, "end": 4, "member_id": "m-research"}],
  "assets": [],
  "route_digest": "preview-result"
}
```

提及区间为原文 UTF-16 半开区间，前后端须覆盖 emoji、组合字符、全角标点和换行。服务按原文校验位置、成员与名称。纯文本也必须解析。预览到发送期间有人改名、暂停、离开、失权或路由变化，返回冲突和新预览，用户确认后重新发送。不能悄悄把一人改投全员。

- 无访问权的资源按现有约定隐藏。权限不足返回 403，资源不存在或不可见返回 404，版本、内容指纹或路由冲突返回 409，输入不合法返回 422，容量不足返回 429 或 503 并给出重试建议。超时后优先使用原请求号查重。
- 事件至少包括 post.created、turn.queued、turn.started、turn.waiting、turn.finished、turn.failed、turn.stopped、turn.reconciliation、membership.changed、item.changed。增量文本单独标明临时性，终态从持久快照替换。只发送可公开的文本与摘要，禁止原始思考、密钥、工具原文和私有卡片进入公共流。
- SSE 断线先按游标补事件，过期则重新取快照。相同序号重复到达只应用一次，缺号先补齐。不要用 post_seq 恢复晚到的答复。账号切换、退出和撤权时断开并清空旧缓存。

## 4. 投递与恢复原则

1. **接受。** 校验成员、预算、路由和附件。一个短事务内分配序号、保存帖子、目标、成员回合、待投递项、公开事件和命令回执。零目标照常保存帖子。事务外唤醒，定时扫描负责补漏。
2. **领取。** 每成员会话最多一项执行。领取最早可执行项，原子记录租约代次。其他成员可并行。二次检查成员任期、暂停、根序号、权限和额度。未获得有效租约不能写结果。
3. **执行。** 将 operation_id 映射到稳定的原生输入，执行前持久化意图，接收后保存可查回执。不要假定消息总线永久保留回执。进程丢失后用输入、回复、工具和发布记录逐项核实。
4. **收尾。** 以真实终态和最后可见正文形成结果。无公开正文、正在等人、拒绝、失败、部分交付分别显示。回合终态、公开摘要和触发下一步的意图一起写入。投递成功不代表任务完成。
5. **撤销。** 在同一群版本操作中先更新截止线，以原帖根序号判定旧工作，再中止相关原生操作。撤销未开始的投递和未决卡片。延迟的取消必须绑定原执行代次，禁止误停新帖。新成员不得继承旧任务。
6. **对账。** 保证逻辑命令和可见回复去重。数据库与外部执行无法合并为单一事务。只有确证未接收才能自动补投，证据不足进入待核对，保留会话占用，禁止自动重做有外部影响的动作。

| 内部状态 | 正常后继 | 恢复判断 |
|---|---|---|
| queued | dispatching、stopped、revoked | 无发送意图且仍有效时可重新领取 |
| dispatching | running、failed、reconciling | 有回执接管，明确未收可回 queued，未知转核对 |
| running | waiting、completed、quiet、failed、stopping、reconciling | 查准确回复 ID、终止原因及工具回执，禁止取“最新一条”代替 |
| waiting | running、stopping、failed、reconciling | 核对原审批、提问、外部等待或插件期限，重复回答只消费一次 |
| stopping | stopped、revoked、reconciling | 有取消回执才结束。外部操作未确认需继续核对 |
| reconciling | 依据证据进入真实运行或终态 | 人工处置记录操作者、依据和版本，不伪造交付成功 |
| completed、quiet、failed、stopped、revoked | 不覆盖终态 | 重试产生新尝试。迟到结果只登记审计，不能启动接力 |

## 5. 权限和上下文

| 材料 | 默认传给谁 | 校验与失效 |
|---|---|---|
| 用户原帖和公开回复 | 被唤醒且可见该段历史的成员 | 当前房间、成员任期、授权起点和根请求。引用包含作者及来源，不能授权操作 |
| 私聊、个人记忆、个人工作目录 | 仅原私有范围 | 群默认无权。用户手动选取材料后以审核过的副本公开，后续不自动同步 |
| 知识库、MCP、技能、浏览器工具、文件预览 | 仅有明确配置且执行身份可用的资源 | 复核工具列表、资源引用、工作目录、外发和下载权限。能力缺失明确降级 |
| 审批、凭证、插件卡片 | 仅授权审批人进入受限详情 | 绑定 owner、成员会话、reply_id、调用 ID、实际参数、版本与期限。群中只给状态和入口 |
| 交付物 | 授权后的原帖与事项 | 先验收后发布。使用版本化引用，下载时再验权。改派、撤权、删除均重查 |

按成员保存已纳入有效输入的历史事件游标，区分用户已读和 Bot 已消费。以投递快照固定历史上界，带上触发片段、原始任务、最新有效补充和未见的公开完成回复，按新到旧选取再按时间排序。允许因预算舍弃历史，但要记录遗漏范围。模型预算包括系统指令、工具、附件和输出预留。群历史不能以重复拼接的形式在每轮增长。已撤销内容若进入了历史摘要、缓存或模型上下文，停止复用该会话并从授权范围重建。

