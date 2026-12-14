# P1 持续协作与 Bot 主页实施记录

2026-12-12 · [任务与验收清单](p1.md) · [总计划](../orca-bot-group-implementation-plan.md) · [发布标准](release.md) · [P0 基线](p0-results.md)

**可在单账户本地环境试用。生产 G0、G1 均未签发。** 本轮按用户要求提前开发 S06–S09，保留原发布顺序。测试使用离线模型与临时库。未对业务库执行迁移，未开启线上服务或外部发送。

## 五分钟试用

1. 按 [README](../../README.md) 准备前后端。空白演示环境可执行 `uv run --frozen python -m super_agent.demo --prepare --output .runtime/p1-demo`，再运行输出中的启动命令。已有本地 API 设置 `HARNESS_GROUP_MODE=on` 后重启。用 `GET /workbench/capabilities` 确认当前账户返回 `groups=on` 和 `collaboration=1`。
2. 从助理名册打开自己的 Bot 主页，选择模型并保存，打开主聊。邀请其他 Bot 时，核对分享预览，按需勾选文字和添加本地文件。选一人进入独立咨询，选多人创建讨论。来源会话保留跳转链接。咨询不会把未选的私聊历史、记忆、工具记录带进群。
3. 在群设置中启用「允许 Bot 点名和交接」，设置一位默认回复者。在新话题输入「请教一个问题」「请教并拒绝」或「接力」，观察发起、回答和回执。关键词只用于离线演示。在线模型由其工具选择和最终输出决定是否交接。
4. 在原帖点「汇总」，指定汇总者、需要的成员、等待秒数和缺失策略。输入 0 立即检查。重新汇总生成新记录，保留旧回答版本。
5. 点「交办」，选本人或 Bot，填写目标和验收要求，核对共享内容。可先用「你好」测试。审批、工具确认和文件查看进入相应版本的执行会话。核验成功后手写摘要并发布。可以在原帖、Bot 主页和任务页回查。改派前先停止在途执行并等到终态。

[话题、交接和交办截图](p1-topic.png) · [Bot 主页截图](p1-bot.png)

## 数据与运行开关

- [群存储](../../src/super_agent/groups/store.py)扩展表版本从 1 升到 2。新增 `harness_bot_profile`、`harness_group_root`、`harness_group_summary`、`harness_work_item` 和[记忆历史](../../src/super_agent/records.py)表。旧回执及帖子保留，旧帖子不追溯启动自动派工。
- 本地启动自动建表。目标环境先在备份副本演练，停止旧写入，按部署配置运行 `uv run --frozen python -m super_agent.migrate`，核对版本后再启动新版节点。所有节点使用一致的开关与账户名单。勿使用无法识别新事项的旧版继续写入。
- `HARNESS_GROUP_MODE` 默认为 `off`。`HARNESS_GROUP_RELAY` 默认为真，每群仍需主动开启。关闭后阻止新接力，已进入执行的回合允许收尾，排队中的接力在检查时撤销。`HARNESS_GROUP_ASSIGNMENTS=false` 阻止新交办、改派、修订、发布和待启动事项恢复。已创建 Run 仍按原执行器运行，重新开启前核对挂起事项。停用群入口前请先解除不希望保留的暂停。
- 回退先停止新接收，逐项核对已启动的私有 Run、群回合和待确认结果。必要时在原入口取消。`readonly` 留出只读检查和群停止操作，`off` 隐藏群入口。两者都不会替用户停止所有私有 Run、清空历史、删除目录或重置 Bot 暂停设置。

<a id="s06"></a>

## S06 话题、接力与汇总

[协作路由](../../src/super_agent/groups/collaboration.py) · [模型与调度](../../src/super_agent/groups/dispatch.py)

- T06.01 话题和主群有独立房间、任期 ID、搜索深链、队列及停止范围。成员调整在同一事务同步。空标题取首帖前 42 字或附件名。
- T06.02–03 只处理成功终态。正式 `request_peer` 优先于同轮文本点名。`ask` 通过 `reply_peer` 回答或拒绝，普通文本答复也可生成回执。`handoff` 单向交接。保存触发段、父操作、根帖与截止。发起人不占槽等待。排队截止 15 分钟，开始推理后使用原调用超时。失联、撤权和过期显示在原操作，不能保证另起一次模型回执。
- T06.04 默认每根帖自动派发 6 次，深度 4，每次回复最多派发 3 人。根帖同事务预留次数和估算 token，默认上限 120000，每次预留最多 20000。按返回用量结算，缺少回执时保守计入该次预留。手工继续每次增加 1–6 步，界面默认 2，最多 3 次。capped 仍受运营配置上限约束。实际生成可超过预估，不能把这个值当作供应商硬账单上限。
- T06.05 汇总保存回答 ID 与版本，每份入模最多取 3000 字。缺少答复按策略等待、标明缺失或暂停。等待计划可重启续查，已提交的汇总不会自行重做。

<a id="s07"></a>

## S07 Bot 主页与邀请

[后端](../../src/super_agent/groups/bots.py) · [主页](../../web_ui/frontend/src/pages/groups/BotHome.tsx) · [单聊邀请](../../web_ui/frontend/src/pages/groups/Invite.tsx)

- T07.01–02 同一身份保存一个主聊指针，删除后可重建。新建个人会话按显式模型、Bot 偏好、前端传入的账户默认模型选择。原有会话和群成员保留自己的配置。工作区类型跟随服务，权限模式受部署配置限制。通知开关目前控制群文件提醒。
- T07.03 暂停单个 Bot 或整个账户的新工作。私聊与群预览拒绝新请求，已排队的回合和待启动事项可挂起，恢复后重新检查资格。接力有排队截止。已有执行与待确认操作单独处理。未覆盖 P2 自动化调度。
- T07.04 任务页、主页、原帖读取同一个事项。支持状态、超过一天未更新、交付、未读、负责人或来源筛选。筛选保存在当前标签页，未读进度存在服务端。稍后提醒依赖服务扫描和页面读取，无站外通知。
- T07.05 从「@ 邀请 Bot」进入，独立于文件和技能选择器。候选来自当前普通会话最多 20 条消息中的可见文字。确认后创建同一账户下的新讨论，只提交预览文字与选定附件。回复通过来源链接查看。取消预览不启动调用。网络中断可能留下已创建但尚未发帖的讨论。

<a id="s08"></a>

## S08 事项与正式交办

[事项服务](../../src/super_agent/groups/items.py) · [执行入库](../../src/super_agent/run_store.py) · [前端](../../web_ui/frontend/src/pages/groups/Collaboration.tsx)

- T08.01–02 交办先保存待启动意图和请求号。执行与事项关联在同一事务提交。评论仅留在事项，文字补充通过 `reply_to` 指向具体 Run，附件在交办时显式选择。未提供评论附件版本。启用 Bot 交办依赖 `HARNESS_CORE_RUNS=true`，生产环境需显式配置。
- T08.03–05 运行可使用该身份已获授权的私有资源。插件、凭证和文件确认仍在私有执行会话。改派检查当前事项版本、Run 和成员资格，旧执行未结清时禁止改派。转本人不调用模型，换 Bot 新建执行会话。修订受原 Run 限制，保留原始资料及历次链接。每个成功 Run 可手工发布一次摘要，附结果摘要值。交付文件保留原访问控制，不自动转发。
- T08.06 支持等待、稍后、关闭、取消和重开。移出成员或归档阻止新启动和原成员发布，已启动的私有工作仍由本人在执行会话中核对和终止。需要修改共享范围时请重新选择资料交办，改派沿用原先选择的副本。

<a id="s09"></a>

## S09 模板、记忆与工作区

[记忆接口](../../src/super_agent/memory_api.py) · [代码快照](../../src/super_agent/groups/jobs.py) · [工作区](../../src/super_agent/workspaces.py)

- T09.01–02 可从空白角色、内置审稿人样例或 `super-agent.role.v1` JSON 创建。清单只含格式、名称、提示词和职责。预览检查重名，确认后创建，默认不可邀请。模型、技能和连接器另行配置。导出前仍需人工检查提示词内有无私密资料。暂不兼容 Orca 原生配置包。
- T09.03 按当前账户、Bot 和主题记录个人记忆版本。恢复要求当前版本匹配并生成新版本，删除一并清除版本。整理间隔默认 0 天，启用后在访问主页时检查重复段落。人可采纳或推迟，不做后台自动改写。
- T09.04–05 worker 复用私有 Run。local 每次新交办创建 `job-<session_id>` 工作目录，修订沿用同一目录。`HARNESS_TEAM_CONCURRENCY` 默认 4，限制账户活跃交办数量。主页标示活跃、历史保留或会话缺失。`HARNESS_WORKSPACE_TTL` 默认 3600 秒，仅影响缓存，不删除目录。尚无每项硬磁盘配额或自动清理。
- 仅在本地服务和本地工作区、管理员已配置 `HARNESS_GROUP_CODE_SOURCE` 且主动勾选时，才将该 Git 仓库固定提交的普通文件复制到 `source`。不带未提交内容与 Git 元数据，遇到链接、子模块、`.env` 前缀等受限路径会拒绝。默认上限 2000 个文件和 32 MiB，字节数由 `HARNESS_GROUP_SNAPSHOT_BYTES` 指定。只应使用已审查的仓库。**本地独立目录没有操作系统沙箱隔离**，不适合不受信任的代码。Docker、Kubernetes 的卷恢复尚未联调。

## 验收证据与 T09.06

[专项测试](../../tests/test_collaboration.py)共 14 项。下表列出本地勾选依据及其余任务已有的部分证据。复选框只代表当前本地实现范围，线上验收另计。

| 任务和同号用例 | 直接证据 |
|---|---|
| T06.01–03 | `test_topics_and_relay` 验证同名话题隔离、首帖命名、搜索、停止、关闭重开、同步名册、正式请求、拒绝及回执。`test_relay_limits_and_stop` 验证过滤引用及长文本真实触发位置 |
| T06.04 | `test_relay_limits_and_stop`、`test_capped_relay_does_not_override_operator_limit` 验证循环、重启、人工追加、停止、预留释放和运营上限 |
| T06.05 | `test_summary_snapshots`、`test_pending_summary_after_restart` 验证缺失处理、并发请求去重、版本快照和待汇总重启 |
| T07.01–03 | `test_private_home_and_pause`、`test_queued_pause_and_resume` 验证并发唯一主聊、删除后重建、新任务、私聊拒绝及队列跨重启恢复 |
| T07.04–05 | `test_item_wait_and_reopen`、`test_private_home_and_pause` 与浏览器邀请流程验证未读、来源校验、空白咨询及选中文件。原聊天文件选择另有浏览器回归 |
| T08.01、T08.04 | `test_assign_and_human_takeover` 与 `test_item_recovers_across_replicas` 验证一次建单、补链、并发改派、转本人和再次派给其他 Bot |
| T08.02–03、T08.05–06 | `test_assignment_revoked_and_owner_scoped`、`test_item_wait_and_reopen`、`test_worker_snapshot_and_revision` 及发布测试覆盖撤权、账户隔离、评论、等待、修订、发布去重。插件独立回归 |
| T09.01–03 | `test_portable_role_and_memory` 验证本项目角色清单往返、重名、敏感字段拒绝、整理提案、过期版本冲突和恢复 |
| T09.04–06 | `test_worker_snapshot_and_revision` 验证临时 Git 仓库、源文件不变、选定附件参与执行、成果与修订关系。`test_p0_migration_and_legacy_idempotency` 在临时库模拟旧表版本并重复迁移 |

### 可复现检查

- `uv run --frozen pytest -q -rs` 通过 180 项。增强部分断言后另跑 `uv run --frozen pytest -q tests/test_collaboration.py`，14 项通过。完整环境需提供 PostgreSQL 工具和 Redis。`uv run --frozen ruff check src tests scripts`、`uv build --wheel` 及离线 `uv run --frozen python -m super_agent.demo` 通过。
- `PYTHONPATH=tests uv run --frozen --with pgserver python scripts/verify_group_replicas.py --samples 2` 通过。[双进程脚本](../../scripts/verify_group_replicas.py)使用临时 PostgreSQL 和 Redis，覆盖 P0 两次进程中断、重放、交付与下载，P1 话题、回执、并发主聊和交办。2、8、32 人各两次采样仅作冒烟验证。
- 保持 Vite 运行，设置 `CHROME_BIN` 后运行 `uv run --frozen --with playwright python scripts/verify_group_ui.py --collaboration --output .runtime/orca-p1/ui`。见[浏览器脚本](../../scripts/verify_group_ui.py)。P1 流程通过，窄屏 390 px 无横向溢出。去掉 `--collaboration` 可跑 P0。自动已读请求断网异常修复后，P0 连续两轮通过。
- `scripts/verify_web_ui.py` 默认和 `--team` 均通过。`scripts/verify_plugin_cards.py --chat --lang zh` 和英文版各通过 30 项，无页面错误。均为本地演示。
- `pnpm --dir web_ui build` 通过，Vite 提示部分包大于 500 kB。前端 ESLint 0 错误、18 警告。本轮前端文件 Prettier 通过。全仓 `pnpm --dir web_ui format:check` 仍被既有 `timeline-stage.ts`、`dialog.tsx`、`useAvailableModels.ts`、`pages/setup/index.tsx` 四处格式问题阻断。

### 发布前剩余工作

1. 先完成 [G0 缺项](p0-results.md)，在目标旧库副本演练迁移、只读回退、真实凭证撤销和多节点版本一致性。
2. 按 [P1 清单](p1.md)未勾选项补齐实现。重跑 A06、A08，补实模计量、暂停边界、配置变更及接力事务断点 F07。
3. 补 A07、F09 从群交办到插件审批、补充、改派、文件交付和故障接管的完整链路。补 A09 工作区配额、卷恢复、清理及历史文件可读验证。完成后再判定 G1。
