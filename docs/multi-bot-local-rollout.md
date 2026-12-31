# 多 Bot 项目执行与共享验收

[实施计划](multi-bot-upgrade-plan.md) · [M0 和早期试验记录](multi-bot-verification.md)

使用工作区版本，Python 3.11 锁定环境和本机离线模型。日志目录为 `.runtime/multi-bot/c7d22b2/dev/`。下表区分已执行的检查和真实环境待验证项。原始工作目录只使用临时合成 Git 仓库。

| 任务 | 本轮实现与本地结果 | 复查入口 |
|---|---|---|
| MB1-01 | 主聊、原生建队、邀请与群配置使用同一成员身份及配置来源。在途版本固定，导出移除凭证与本机路径 | `test_project_operations.py`、`test_assistant_workspace.py` |
| MB1-02 | Codex、Kimi、Claude 配置按可用参数、模型与凭证状态预检。三路临时启动器通过；缺能力、返回模型不符、角色冲突均阻断 | `test_project_runtimes.py`、`test_bot_runtimes.py` |
| MB1-03 | 角色卡逐人确认，两人通过、一人纠正后补入，双端同时创建和重启不重复建人 | `test_project_collaboration.py`、`test_mirror_lake.py` |
| MB1-04 | 项目、基线、成员、路径、目标与期限绑定，调用和发布复核授权。目录移动、链接、跨项目和归档均阻断 | `test_project_evidence.py`、`test_project_workers.py` |
| MB1-05 | 713 个文件共 35,990,157 字节，另有四份职责文档。展示容量差额后仅保护选定材料 | `test_project_workers.py` |
| MB1-06 | 三批增量和双层恢复，对照暂存与工作树。磁盘满、文件漂移和损坏保护均通过 | `test_project_workers.py` |
| MB1-07 | 每个执行尝试绑定独立 Run，保护阶段重启后仍需复核，交还未决阻止回收 | `test_mirror_lake.py`、`test_project_collaboration.py` |
| MB1-08 | 按文件隔离修改、独立验收再确认交还。用户中途编辑、同一路径争用、写后丢回执重试与只读核对均通过 | `test_project_collaboration.py`、`test_project_evidence.py` |
| MB1-09 | 稳定拓扑排序，可选节点、依赖分支、动态补人及重排 | `test_project_operations.py`、`test_mirror_lake.py` |
| MB1-10 | 授权与审批绑定目标、依赖、路径、版本和期限。退回补证、冲突裁决和再次审批通过 | `test_project_evidence.py`、`test_delegation_recovery.py` |
| MB1-11 | 审核版本保存观察记录、报告、差异与限制。同名证据分离，下载和交还时复查摘要 | `test_project_evidence.py`、`test_project_collaboration.py` |
| MB1-12 | 三成员各 22 轮，窗口 32000 降至 25000，至少两次检查点，重启和取消后核对用量 | `test_project_context.py` |
| MB1-13 | 桌面进入，390 像素刷新、改派、审批、查看差异、按文件交还并返回原任务 | `scripts/verify_project_ui.py` |
| MB1-14 | **待验证**。两个镜湖离线批次，各五项分工、三份合成日志。未使用真实代理和游戏现场 | `test_mirror_lake.py`，真实准入见下表 |
| MB2-01 | 用测试主体逐项核对负责人、执行者、观察者、访客与另一租户同名用户，按项目、身份、角色、动作和资料检查 | `test_project_sharing.py` |
| MB2-02 | 独立共享投影，在途撤权、发布前阻断、重启后旧链接和旧权限失效 | `test_project_sharing.py`、`test_shared_bot_access.py` |
| MB2-03 | 项目决策提议、批准、替代、回滚、到期。在途变更提示，来源授权失效后停止引用 | `test_project_operations.py`、`test_project_sharing.py` |
| MB2-04 | 人工勾选提取复核建议，按作者与角色去重，经批准后使用，保留来源 | `test_project_evidence.py` |
| MB2-05 | 时区与跨日工作时间、静默期、频率限制、停机补扫、双调度器去重、夏令时 | `test_project_operations.py`、`test_bot_followups.py` |
| MB2-06 | 组织、外部用户、线程、事件、根任务显式关联，回放与编辑顺序保护，配置可撤销 | `test_project_sharing.py` |
| MB2-07 | **待验证**。合成 Slack 线程、访客和执行者、两位成员、人审、回执丢失、排空后对账及重启均通过 | `test_slack_thread_to_two_members_and_drain` |
| MB2-08 | **待验证**。七类签名协议和授权路由已离线测试，Google 和会议入口只读 | `test_project_bridge.py`、`test_project_sharing.py` |
| MB2-09 | **待验证**。本机验证设备权限收窄、凭证轮换、离线取消协议。物理双机未联调 | `test_group_extensions.py` |
| MB2-10 | 元数据审计、保留例外和清理预览。活跃与在用证据排除，失败可重试 | `test_project_operations.py` |
| MB2-11 | 租户与模型并发、排队退避、运维视图、按币种费用告警、停用与排空恢复。双租户长稳已通过，7,200.11 秒、478 轮，口径见结果批次 | `scripts/verify_project_soak.py`、`test_project_operations.py` |
| MB2-12 | **待验证**。合成身份和离线协议具备复测入口。未获授权的测试租户、设备及外部回执分开登记 | 下方真实验收登记 |

## 复现及回退

从仓库根执行。下列验证仅使用临时数据和离线模型。执行浏览器脚本前按仓库说明启动 Vite。浏览器测试需要 Playwright 和本机 Chromium，双实例 PostgreSQL 运行还需要 Redis。

```bash
uv run --frozen pytest -q tests/test_project_*.py tests/test_mirror_lake.py
PYTHONPATH=tests uv run --frozen python scripts/verify_delegation_matrix.py --only project_matrix
PYTHONPATH=tests uv run --frozen --with pgserver python scripts/verify_delegation_matrix.py --postgres --only project_matrix
uv run --frozen --with playwright python scripts/verify_project_ui.py --ui http://127.0.0.1:5173 --output .runtime/project-ui
PYTHONPATH=tests uv run --frozen python scripts/verify_project_soak.py --seconds 7200
```

- 准入使用 `HARNESS_MULTI_BOT_MODE=on`、`HARNESS_MULTI_BOT_PROJECTS=true` 和 `HARNESS_MULTI_BOT_SNAPSHOTS=true`。本机项目只绑定操作者选择的 Git 目录。托管身份使用明确上传的材料。隔离修改仅生成文本差异。只有本机管理员额外启用 `HARNESS_MULTI_BOT_HANDOFF` 并确认选中路径后才写回。交还不会执行 Git 提交、推送、删除或任意命令。
- 工作台先选项目与材料，预览差额，确认保护，逐人核对角色、职责文件、执行方式和授权目标。将生成的分工交给负责人。保护节点完结后在工作台核对恢复证据，才能继续实测。验收材料由负责人提交，覆盖类型属于人工声明。没有证据时保留“未实测”。审阅差异、准备交还与最终写入为独立动作。批准过期后只允许撤回或核对实际结果。出现未清理的备份、目录漂移或未知文件版本时保持阻塞，保留现场供管理员核查。
- `HARNESS_MULTI_BOT_SHARING`、`HARNESS_MULTI_BOT_KNOWLEDGE`、`HARNESS_MULTI_BOT_OPERATIONS`、`HARNESS_MULTI_BOT_CHANNELS`、`HARNESS_MULTI_BOT_DEVICE_TOKENS` 分别控制共享、知识、运维、渠道、设备。渠道还需 `HARNESS_GROUP_CONNECTORS` 中的单项开关，Teams 和会议分别使用 `HARNESS_MULTI_BOT_TEAMS` 与 `HARNESS_MULTI_BOT_MEETINGS`。发布前只对隔离实例显式启用所需子集。
- 停止新委托先切 `drain` 并重启匹配版本的服务。查看项目 `/operations`、`/outbound` 与 `/desk`，逐项核对租约、待审批、交还和未确认外发。允许撤权和登记既有结果，禁止领取新外发。对账后切 `off`，保留数据库增量表和证据。恢复前核对连接器白名单，逐项开启，确认旧授权与已领取的操作不可重放。

## 真实验收登记

工作区基线为 `c7d22b2`，AgentScope 2.0.13。表内每行的真实环境版本、外部回执与具名验收人均待登记。责任列为建议负责职能。未实测项均保持关闭，不能用协议测试替代签收。复核时另记版本、时间、授权主体、最小范围、去标识化请求与回执编号、异常结果和回退人。

| 范围 | 负责职能 | 复核所需授权与风险 | 通过条件 |
|---|---|---|---|
| MB1-14 Codex、Kimi、Claude 逐个 | 运行平台、项目负责人 | 独立沙箱、真实登录、模型与工具白名单、获准项目副本。防止静默换模型、凭证或本机目录泄露 | 三者各记录成功及受阻案例，两个真实批次走完 E～G，核对实际费用和目录差异 |
| MB2-07 Slack | 集成、工作区管理员 | 两名不同权限用户、独立线程、两位成员与负责人。防错发、回流和重复发送 | 正常回原线程一次，过期、错线程、附件越权、丢回执均能阻止或核对 |
| MB2-08 Teams | 集成、组织管理员 | 指定租户与线程的认证网关，访客和撤权边界 | 同线程回传及跨组织拒绝 |
| MB2-08 GitHub | 仓库管理员 | 指定 Issue 或 PR 的读和评论权限，避免机器人回流 | 只读拒绝、授权评论、仓库变更及去重 |
| MB2-08 Linear | 项目管理员 | 指定项目与状态白名单，防止取消或改派后回写 | 授权状态更新、撤销与过期事件拒绝 |
| MB2-08 Webhook | 对接服务负责人 | 受信签名、时间窗、幂等键。明确接收端能否去重 | 伪造、重放、超时未知与回执对账 |
| MB2-08 Google | 数据管理员 | 只读授权日程行动项，隔离接收范围 | 确认授权、撤权和禁止回写 |
| MB2-08 会议 | 会议组织者 | 仅接收获准纪要行动项，无自动录音或实时入会 | 参与者和接收者分别授权，未授权材料拒绝 |
| MB2-09 物理设备 | 终端平台 | 两台设备、一项受限任务、轮换与撤销权限 | 断网重连、重复领取、离线取消、迟到结果和旧密钥拒绝 |
| MB2-12 测试租户 | 身份平台、产品和测试 | 两租户真实身份、共享与提醒权限、各渠道和设备记录 | H～J 联合演练完成，逐项复核风险、授权版本、回退与恢复 |

三类 CLI 仅限本地隔离环境。运维先开启 `HARNESS_MULTI_BOT_RUNTIME_PROBE`，再通过 `HARNESS_MULTI_BOT_LAUNCHERS` 指定独立隔离的只读启动器。每个启动器需要可执行文件路径、版本、模型及明确的认证和隔离状态。运行时必须回报实际模型；缺失或冲突时停止。配置声明本身不能证明真实隔离。

渠道使用 `super_agent.delegations.bridge:create_app` 工厂，每条绑定单独部署。环境前缀为 `PROJECT_BRIDGE_`，配置服务地址、项目、绑定编号、提供方、组织、资源、外部身份、机器人身份和签名。凭证由受控运行环境提供。先执行 `scripts/verify_project_channel.py --provider slack` 等本地配置检查。真实发送还需逐项批准的出站编号、版本和单独的发送开关。严禁将密钥、原始工作区或未经脱敏的事件放入仓库。

## 结果批次

以下按执行顺序保留排错过程。同一项以最后一次复测为准。

- `transfer2.log` 16 项通过。首次回归发现拓扑重排改变了原有通知顺序，调整为逐个取最靠前的可执行节点后通过。
- `workspace3.log` 9 项通过。覆盖三个工作模式、三种交还路径、三人角色卡、共享权限和七类渠道。各渠道使用本机认证桥的等价事件，没有发送网络请求。模拟回执不能用于证明已送达。
- `soak-smoke.log` 2 秒验证脚本可用，正式长稳结果另计。

- `runtime3.log` 4 项通过。使用临时可执行文件，验证三种事件流、模型冲突和未观测、取消与超时，不能用于证明已登录。`dag3.log` 15 项通过。覆盖修订后下游重排与增派、重启、跨日和夏令时、双扫描器、暂停与清理预览。

- `art2.log` 4 项通过。两位执行者交还同一路径、项目移动和归档、退回补证、同名证据校验、损坏与撤权均通过。`ctx1.log` 3 位成员各 22 轮工具调用，窗口由 32,000 缩至 25,000，每位至少两次已提交压缩。重启后拒绝下一步，仍然只有 3 份回执。

- `cli4.log` 7 项通过。三套临时隔离启动器经过角色卡、只读授权和审批后在子任务产生正式回执，验证目标值与返回模型，用量为每路 92 个测试 token。真实授权验收归入 MB1-14。`role5.log` 30 项通过，1 条进程退出警告。`device2.log` 2 项通过。`project-desk1/` 保存真实 Chromium 桌面授权与窄屏差异截图。`build9.log`、`lint9.log` 通过，ESLint 有 18 条既有警告。

- `lake1.log` 两个独立批次均从保护恢复到最终交还，通过重启、分别批准、否决方案再修订和回归。每批 5 个节点、5 份交付、3 份合成日志，站立、跳跃、战技、遮挡均为合成对照，未进行游戏实测。`tenant1.log` 三个阶段撤权通过，`ops5.log` 8 项通过。

- `project-desk4.log` 桌面进入，390 像素刷新、改派到新身份并重新批准，同一任务核对差异、交还并返回原深链。`bridge1.log` 31 项本地协议及身份测试通过，出站仅使用 HTTP 模拟传输。

- `ops6.log` 11 项通过。含原生团队及群设置运用角色默认、逐成员覆盖、决策替代前后引用和变动提示、按币种费用告警、已引用材料排除、保留例外和清理失败重试。

- `transfer4.log` 七项通过。用户文件变动、职责材料移动、已验收证明被篡改均不写回。交还前可撤回，丢回执后仅核对不改文件时间。`project-desk6.log` 补测 390 像素撤回再批准及模拟渠道拒收对账，含 `project-desk6/channel-390.png`。

- `rollback1.log` 通过。模拟 Slack 线程先到，两个成员读取授权材料，未收齐时禁止批准。过期批准不能领取，另一次领取后丢回执，停用连接器并依次进入 drain、off、on，排空期间核对既有回执，重启后拒绝旧授权和重复领取。`full-matrix-pg.log` 与 `full-matrix-sqlite.log` 各通过 20 场。首次 PostgreSQL 运行发现按模型分组表达式的参数不一致，已修复并复测。

- `faulttenant1.log` 通过。租户甲上传时注入磁盘满，清除故障后再注入派发限流，租户乙可独立执行和取消。`suite5.log` 首次全量有一项 SQLite 锁冲突，`late2.log` 增加取消恰逢取得写锁的故障点后连续 20 次通过。

- `dual6.log` 中 2、8、32 位群成员分别进行 20 轮，完成阶段 p50/p95 分别为 57.0/61.6、56.8/57.8、222.7/227.5 毫秒，均为离线模型。`crash6-sqlite.log`、`crash6-pg.log` 各通过六处进程强停与唯一发布。`team6.log`、`mb6.log`、`group6.log`、`demo6.log` 通过，中英文 PPT 聊天各通过 30 项且无页面错误，Node 两项均通过。

- `repeat6.log` 100 次回放通过。`suite6.log` 329 项通过，存在一条关闭事件循环的警告，定位到旧团队测试结束时原生负责人还在探测工作区。测试改为等待该会话结束，`shutdown7.log` 将同类警告按失败处理，连续 20 次通过。`soak-current.log` 在最新工作区追加 12 秒密集短测，65 轮、390 次限流、195 次取消；单独统计，不计入两小时。

- `suite7.log` 在 Python 3.11 上启用 `-W error::pytest.PytestUnraisableExceptionWarning`，329 项全部通过（696.66 秒），无警告。`matrix7-sqlite.log`、`matrix7-pg.log` 各通过最终 20 个双调度器场景。Ruff、`git diff --check`、前后端构建及格式检查通过，ESLint 18 条警告、0 错误。

- `soak-2h.log` 在 2026-12-30 18:33:06 至 20:33:06（UTC+8）执行，退出码 0，实测 7,200.11 秒、478 轮。SQLite 合成双租户，甲每轮并发请求 8 次且模型上限为 2，乙并发请求 1 次。4,302 次准入中按预期拒绝 2,868 次，其余 1,434 条 Worker 记录全部取消，乙 478 次均准入。每轮双向越权查询都返回 403，共 956 次。单轮从并发准入、查询到取消的 p50 为 94 ms、p95 为 132 ms，不含轮间休眠。这是本机准入与隔离测试，不代表实际模型吞吐或生产延迟。长稳进程使用启动时加载的代码，后续分组查询、根任务统计和交还等改动另用最新工作区的短测、双库矩阵与全量回归核验。
