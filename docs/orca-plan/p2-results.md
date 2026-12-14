# P2 自动化、共享、渠道和跨机协作

2026-12-12 · [任务和同号验收](p2.md) · [P0 / P1 收尾](closeout.md) · [发布手册](release.md) · [阶段台账](coverage.md)

**可在隔离环境试用，G2 未签收。** 开发范围覆盖 S10–S13。群日程、受限共享和远程文字问答在本机运行。外部服务使用模拟端点，设备使用两套独立服务。没有向真实渠道、邮箱或设备发送内容。下文逐项标明差距。

## 启用和回退

1. 用 [README](../../README.md) 准备独立数据目录。测试服务启动前设置下面的变量。预览和手动触发无需定时角色。需要自动运行时只在一个调度节点设置 `HARNESS_SCHEDULER=true`。若演示命令已经显式赋值，直接修改该命令里的值。
2. 打开群聊 → 群协作管理 → 群日程，选择任期、规则及正文，核对未来三次，保存草稿，启用后点“立即运行一次”。可从原帖“更多协作”创建带来源的规则。日程页和 Bot 主页可查已配置记录。时间线显示触发来源，历史可跳回原帖。
3. 单独开启需要的能力。`GET /workbench/capabilities` 中的 `extensions` 返回节点配置和管理员身份。`scheduler` 仅描述当前节点，不能证明其他节点健康。旧客户端继续使用群协议 1。

```bash
export HARNESS_GROUP_MODE=on
export HARNESS_GROUP_AUTOMATIONS=true
# 多人功能仅对有可信租户与主体的 OIDC 账户生效
# export HARNESS_GROUP_SHARING=true
# export HARNESS_GROUP_CONNECTORS='["slack","github","linear","webhook","google"]'
# export HARNESS_GROUP_REMOTE=true
```

[桌面日程预览](p2-plan.png) · [390 像素历史与回执](p2-history.png)

**迁移。** [群表版本 3](../../src/super_agent/groups/store.py) 从 1、2 增量加入 `harness_group_link`、`harness_group_exchange`、`harness_group_audit`。保留群、任期、事项及旧回执。先备份，在副本停止旧写入，按目标配置执行 `uv run --frozen python -m super_agent.migrate`，核对 `/readyz`。不要在旧版本节点仍写入时启用。新表保存授权范围、文本、回执和最小审计。操作令牌和配对密钥由独立进程管理。

**回退。** 先暂停计划与连接，再停止接入进程，按能力禁用对应变量并重启。暂停计划保留运行中及完成记录。关闭开关不能撤回已出站请求，恢复前核对发送中、未知和取消未确认的记录。保留旧授权版本、触发水位和事件标识。需要永久取消的授权使用撤销。全局 `readonly` 用于停止和检查，`off` 隐藏群入口。避免向下修改表版本。

## S10　日程与建议

[规则与调度](../../src/super_agent/groups/automations.py) · [公共准入](../../src/super_agent/groups/exchange.py) · [管理和历史](../../src/super_agent/groups/extensions.py)

| 任务 | 已实现和实测 | 支持边界 |
|---|---|---|
| T10.01 | 群、话题及原帖创建草稿，预览三次，显式启用，固定任期执行。退出重加后旧目标失效 | 执行材料是计划正文，结果回到选定讨论。交付通过原帖关联，不自动转发文件 |
| T10.02 | 同一计划和实例唯一。检查成员、暂停及模型。夏令时缺失跳过，重复用第一次。错过多期只补最近一次或跳过，重叠跳过或排队，人工补发独立记账 | 本地时钟和双进程并发已测。独立生产调度进程切换、长队列压力待验 |
| T10.03 | 只读巡检限本群或选定来源帖，检查等待、受阻、本人处理的事项。每轮最多 100 条，最多一条建议。不调用模型和工具。相同事项、状态及执行版本去重。接受才创建跟进，重复决定冲突 | 工作时段外静默。只支持内部事项。接受和拒绝均有并发测试 |
| T10.04 | 手动、定时和带事件编号触发均可追溯。旧 CSV 触发器检查所有者与原策略版本，保留旧 Run、回执、上下文和附件。策略变化后拒绝 | 旧事件仅作为触发依据，不扫描旧库批量重放 |

常用频率支持整点周期内指定分钟、每日、工作日和每周。时区为 IANA 名称，工作区间为同一天左闭右开整小时。cron 五段的分为单值，时为单值或 `*`，日和月均为 `*`，星期为 `*`、`1-5` 或 0 到 7 单值。RRULE 支持 `FREQ=HOURLY/DAILY/WEEKLY`，`BYDAY` 为英文星期缩写列表，周规则必填。`BYMINUTE` 和非小时规则的 `BYHOUR` 取单值。其余字段拒绝。

以下路径都以 `/workbench` 开头。创建、触发和修改带独立 `request_id`，业务重放复用原请求号。`POST /plans/preview` 与 `POST /rooms/{rid}/plans` 共用请求体。`PATCH /links/{id}` 接收 `version` 和 `action`。`POST /plans/{id}/fire` 可附 `event_id` 或旧表的 `source_event`，两者互斥。`GET /links/{id}/history?offset=0` 每页 50 条，可按 `event_id` 查询内部事件编号。最近 50 条授权审计同时返回。

## S11　身份与授权

[共享接口](../../src/super_agent/groups/sharing.py) · [身份校验](../../src/super_agent/identity.py) · [模型输入](../../src/super_agent/groups/dispatch.py)

| 操作 | 所有者 | 同租户已接受邀请 | 无授权、异租户、其他账户管理员 |
|---|---|---|---|
| 原始历史、配置、邀请、交办、审批 | 依现有权限 | 无 | 无 |
| 读取共享投影 | 可查看授权历史 | 仅当前版本本人问答和主动分享的帖子 | 无 |
| 指定 Bot 提问 | 可 | 需单独授权 | 无 |
| 下载 | 按原资源授权 | 限群共享、启用下载且逐文件选中 | 无 |
| 管理日程、渠道、配对、出站 | 需管理员权限 | 无 | 无 |

- T11.01–02 使用发行方、租户、主体产生稳定标识。受邀方从邀请入口复制本人标识，所有者指定 Bot 或群，设 1 小时至 90 天有效期，可要求二次审批。重复接受复用回执。拒绝、离开、过期、撤销后不可自行恢复。单用户本机身份不能开启多人共享。
- T11.03 共享的是明确选择的群内容。生效前的旧帖不能补选。重新启用时重置可见起点和版本。访客查询、搜索和下载走专门接口。访客、渠道和远端来问只带本次正文及角色指令，不带群历史、私聊、记忆、工具和自动接力。角色指令必须适合该受众，勿在其中存放秘密。
- T11.04 校验准入和提交，受限回复只展示完成结果。撤销更新版本，撤销未完成授权回合，旧链接失效。不能追回已读、已下载内容或已提交模型的输入。使用本地签名 RS256 令牌、JWKS、两个租户、执行中撤销和重启验证。真实身份提供方、非管理员组合、过期长时间测试及浏览器跨账户切换仍待补验。

## S12　渠道与工具

[渠道队列](../../src/super_agent/groups/channels.py) · [独立接入进程](../../src/super_agent/channel_bridge.py) · [Orca 参考范围](https://github.com/stablyai/orca/blob/v1.4.306/docs/site/content/docs/bots/connectors.mdx)

**所有提供方均待真实测试租户联调。** 该版本用操作者管理的令牌，未实现 OAuth 授权页面或自动刷新。所有出站均须人工确认。仅在授权测试资源中启用。不要把服务管理员令牌交给外部提问者。接入进程只能在受信边界内运行。

| 任务 | 绑定与能力 | 本机证据和限制 |
|---|---|---|
| T12.01 | 每条连接固定组织、资源、操作者 ID 列表、Bot 和能力。先持久化事件，再独立执行、审批和回传 | 并发重放、原线程、重启、失败重投、未知结果及撤销已测。只接收文本，附件无隐式读取 |
| T12.02 | Slack 团队 ID 加频道或私信 ID，应用提及、私信、既有线程追问，用 Bot 身份原处回复。可启用名单外逐条申请 | [签名](https://docs.slack.dev/authentication/verifying-requests-from-slack/)、过期、篡改、自触发、单次申请及回复载荷已测。申请批准与外发批准分开 |
| T12.03 | GitHub App 安装 ID 加 `owner/repo`。议题及拉取请求提及，编辑做记录，关闭阻断未发任务，原处评论 | [签名协议](https://docs.github.com/en/webhooks/using-webhooks/validating-webhook-deliveries)、提及解析与评论请求。未实现提交代码、创建 PR、自动交办或同步全部状态 |
| T12.04 | Linear 组织 ID 加项目 ID，事项提及或 `bot:短名称` 标签，按事项 ID 回复。删除通知按来源关闭 | [事件格式](https://linear.app/developers/webhooks)、标签解析和 GraphQL 请求。缺项目字段时拒绝。标签移除差异、真实富文本提及和完整生命周期待联调 |
| T12.05 | Google 账户邮箱。分别绑定文件夹 ID 搜索、文件 ID [读取文本](https://developers.google.com/workspace/drive/api/reference/rest/v3/files/get)、固定收件人建草稿和指定草稿 ID [发送](https://developers.google.com/workspace/gmail/api/reference/rest/v1/users.drafts/send) | 模拟验证账户变更、只读拒写、四类请求。搜索最多 10 项，文本最多 4096 字节。发送按草稿 ID，批准前在 Gmail 核对当前内容，未提供草稿内容锁定 |
| T12.06 | Webhook 固定回调地址，事件签名与时效，出站携带 `Idempotency-Key` | 通过真实 ASGI 接入进程验证签名、篡改、重放、回执丢失及超时。回调对端需支持幂等 |

**配置方法。** 在群协作管理创建连接器，核对允许的稳定 ID、资源和写能力，启用并复制连接 ID。每条连接一个独立环境。配置 `BRIDGE_API`、`BRIDGE_API_TOKEN`、`BRIDGE_LINK`、`BRIDGE_PROVIDER`、`BRIDGE_ORGANIZATION`、`BRIDGE_RESOURCE`、`BRIDGE_HANDLE`、`BRIDGE_BOT_ID`。入站配置 `BRIDGE_SIGNING_KEY`，出站配置 `BRIDGE_TOKEN`，Webhook 另需 `BRIDGE_CALLBACK`。凭证通过受控环境注入，远端只用 HTTPS。本机回环允许 HTTP。独立启动所需角色。

```bash
uv run --frozen uvicorn super_agent.channel_bridge:create_app --factory --host 127.0.0.1 --port 8012
uv run --frozen python -m super_agent.channel_bridge
```

仅暴露签名网关的 `POST /events`。主服务 `/workbench/channels/{id}/events` 是受信的管理员接口，不能作为外部回调地址。自定义 Webhook 使用 JSON，必须含 `request_id`、`organization`、`resource`、`actor`、`thread`、`occurred` 和 `text`。`X-Event-Time` 为 Unix 秒，`X-Event-Signature` 为 `sha256=` 加 HMAC-SHA256 十六进制值，签名材料为时间字符串、英文冒号及原始请求字节。最大请求 1 MiB，签名时差不超过 300 秒。业务事件最旧 24 小时，未来容差 60 秒。

**故障处置。** 准入失败最多尝试 4 次后进入死信。明确失败可重试对应阶段。出站领取租约 90 秒。超时或发送结果不确定转 `unknown`，先查原渠道，再填证据确认发送成功或失败。确认失败后才能重发。审批、领取、回执都核对连接或租约。进程异常退出需由运行环境重启，保留队列。不可通过删除事件恢复。

## S13　远程文字问答

[设备协议](../../src/super_agent/groups/remote.py) · [设备端进程](../../src/super_agent/peer_worker.py) · [前端](../../web_ui/frontend/src/pages/groups/Extensions.tsx)

1. 两端开启群和远程能力。接收端为 Bot 建立主聊，在专用群创建远程收件箱并启用。配置 `PEER_LOCAL_URL`、`PEER_LOCAL_TOKEN`、`PEER_INBOX` 和 `PEER_KEY`。每次配对使用独立高熵随机密钥，至少 32 个字符。
2. 运行 `uv run --frozen python -m super_agent.peer_worker --identity`。将输出的协议、设备、Bot、主聊及密钥摘要复制到主机“远程 Bot”，指定不重名的群内名称，保存后复制配对 ID。主机保留至少一名本机成员。
3. 在受信接收端设置 `PEER_HOST_URL`、`PEER_HOST_TOKEN`、`PEER_PAIRING`。运行 `uv run --frozen python -m super_agent.peer_worker`。每 4 秒轮询，最近 90 秒内通信显示在线。当前使用有管理权限的同账户服务认证加配对密钥，**不适合把主机令牌交给第三方设备**。生产前应配置最小权限代理及独立凭证轮换。
4. 从原帖“更多协作”选一位、多位或全选远端，最多 8 位。只发送预览确认的文字，最多 4000 字。改动目标或内容需重新预览。普通输入框的全员点名仅作用于本机，不会隐式跨机。接收端不自动携带主聊历史。远端回答附在原帖，不能继续分派。

| 任务 | 核验与差距 |
|---|---|
| T13.01 | 绑定协议 1、设备、Bot 及主聊 ID。主聊不匹配拒绝。重名、重建、旧协议和真实设备密钥轮换仍需实机矩阵 |
| T13.02 | 对比实际收到的文字与预览，修改内容拒绝。附件、私聊和凭证不自动传输。常见本地路径和密钥模式拒绝，仍需人工核对文字 |
| T13.03 | 两套服务离线恢复、重复答复、群停止及晚答拒绝。24 小时过期。已领取后本机停止显示取消未确认。实际网络中断和设备撤销后的人工核对待验 |
| T13.04 | 桌面及窄屏 Web 使用同一服务协议。旧端不能发起跨机请求。真实移动端、断线已读同步和旧发布客户端矩阵待验 |
| T13.05 | 按下表归档本机回归。真实渠道、两台物理设备和生产环境未签收，保持分项关闭 |

**运维与责任。** 调度维护者检查到期延迟、跳过和阻塞。渠道维护者检查积压年龄、审批、死信、未知回执及令牌轮换。身份维护者复核授权范围和撤销。设备维护者检查离线时间、迟到及取消未确认。平台组核算模型使用量、执行目录、事件及附件增长，确认目标库备份、保留期和告警阈值。当前没有自动清除历史、生产告警规则或新增费用硬上限。先在测试环境确定保留与容量策略。


## 本轮复验结果

| 范围 | 结果 |
|---|---|
| Python 3.11，`uv run --frozen pytest -q -rs` | 206 项通过，0 跳过。1 条异步子进程析构时事件循环已关闭的警告，根因尚未确定。将该警告升级为错误后单独复跑协作和 P2，38 项通过，未复现 |
| [P2 专项](../../tests/test_group_extensions.py) | 23 项通过。含夏令时、规则、并发触发、CSV 授权、巡检双决定、签名身份、运行中撤权、渠道重放、Google 账户变化、Webhook 超时和双服务问答 |
| [双进程演练](../../scripts/verify_group_replicas.py) | 临时 PostgreSQL、Redis 和两进程。强制退出两次、重放、交付下载、P1 并发主聊与交办、P2 同时触发和单次出站领取通过 |
| Chrome | P0 群聊、P1 协作、P2 计划与渠道草稿通过。双窗口同时看到一条[远程回答](p2-remote.png)，桌面与 390 像素宽度均未横向溢出。普通聊天与团队通过。插件中英文各 30 项通过 |
| 离线演示 | 队列、原生任务、SSE、工具确认、挂起重启、下载、回执、发布重启、快照恢复均通过 |
| 构建和静态检查 | Ruff、wheel、TypeScript、前后端构建、`git diff --check` 和本轮群组文件格式通过。全前端 ESLint 0 错误、18 警告。Vite 有大分块提示 |
| 全仓格式 | `pnpm --dir web_ui format:check` 未通过，涉及原有 `components/chat/timeline-stage.ts`、`components/ui/dialog.tsx`、`hooks/useAvailableModels.ts` 和 `pages/setup/index.tsx`。未重排这些无关文件 |

每种规模只取两轮，以下 p50 / p95 为本机离线冒烟样本，单位毫秒。不可据此承诺生产容量。

| 成员数 | 创建 | 发帖及重放 | 完成 | 停止 |
|---|---|---|---|---|
| 2 | 16.8 / 21.2 | 14.9 / 16.2 | 57.9 / 58.2 | 8.3 / 9.5 |
| 8 | 27.3 / 27.5 | 27.9 / 29.4 | 56.8 / 57.1 | 9.2 / 9.9 |
| 32 | 79.0 / 79.7 | 82.2 / 83.2 | 197.5 / 224.8 | 18.6 / 18.6 |

复跑前让 PostgreSQL 测试工具、Redis 和 Chrome 可用。测试浏览器使用已启动的 Vite 与临时 API。若使用系统 Chrome，用 `CHROME_BIN` 指定可执行文件。

```bash
uv run --frozen pytest -q tests/test_group_extensions.py tests/test_collaboration.py
PYTHONPATH=tests uv run --frozen --with pgserver python scripts/verify_group_replicas.py --samples 2
uv run --frozen --with playwright python scripts/verify_group_ui.py --extensions --output .runtime/orca-p2/ui
```
