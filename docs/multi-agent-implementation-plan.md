# 多助理协作与可恢复长任务开发实施计划

2026-12-09 · 首版已实现，生产灰度待验证 · 起始基线 `f2ed455` · AgentScope 2.0.13

## 实施记录

**可运行交付。** 通用助手支持 `ticket-review-v1`。两个固定角色各有独立的 AgentScope 成员身份和会话，同一会话内可提交、补充、预览、批准和下载。成员读取各自所需的 CSV 列，角色获得零个可调用工具。模型判断凭据是否充分，程序逐条校验原文、金额、覆盖率和内容摘要。父任务按记录序号合并，保留重复工单号对应的每一行。界面和选择器已接入下列 20 款白底动物头像。[用户入口与示例](../README.md#工单核查团队)

**执行决策。** AgentScope 2.0.13 的原生 `AgentCreate` 会在创建时派送首条消息，缺少调用方指定的稳定派工号。本版采用阶段 A 的备选路径。父 Run 创建时在同一 SQL 事务保存两份工作包；SQL 版本更新先记录调用意图，模型回执另表按领取编号去重。工作包、尝试历史和预算存入父 Run，文件按 SHA-256 保存。两名成员结束后由程序汇总，汇总不再调用模型。只有父任务的显式批准能发布；原生团队的工具审批继续沿用原会话。[调度器](../src/super_agent/team_runs.py) · [核查契约](../src/super_agent/ticket_review.py)

| 验收环境 | 实测结果 |
| --- | --- |
| SQLite 与离线模型 | 覆盖替换 CSV 后的按列复用、成员单独重试、金额和引文不符、预算追加、取消后对账、准备阶段重启、审批过期及草稿篡改。历史会话消息仍可幂等重放。 |
| PostgreSQL、Redis、共享目录与两个本地 API 进程 | 两副本并发接收同一请求得到同一父任务。模型调用中强停两个进程，重启后保留待对账状态，每个成员只调用一次。另一委托从原草稿恢复并发布，重复批准产生一条成功事件。 |
| Chromium | 在阻断参考图库域名的情况下，创建智能体、键盘选择头像、编辑保存、刷新回读通过。桌面提交工单和预览，手机宽度批准，同一会话可取得报告。 |

**离线对照。** 使用同一离线模型、同一批 4 条工单、同一提示和 600,000 加权 token 上限，各跑 3 次。团队按标准表格报告 5 个预期异常标记，覆盖 4 行，误报 0 个；耗时中位数 2.51 秒，用量中位数 721，发布批准 1 次。通用单助理输出引文摘要，匹配标准表格 0 行；耗时中位数 1.46 秒，用量中位数 15,857，发布批准 0 次。离线模型为团队提供固定角色响应，两个路径的内置工具也不同。此实验验证流程和评分器；真实模型质量、费用与节时收益仍需同权限业务试点。[可复现对照](../scripts/compare_ticket_review.py)

**复验。** 本次 75 项 Python 测试、Ruff、Web 构建和团队浏览器验收通过。前端 ESLint 为 0 错误、18 个既有警告。变更文件通过 Prettier，全仓检查仍报告 8 个本次未改动的文件。运行 `uv run --frozen pytest -q` 与 `pnpm --dir web_ui build`。双副本用例从 PATH 读取 `pg_ctl`、`initdb` 和 `redis-server`。启动本仓库 Vite 后，运行 `uv run --frozen --with playwright python scripts/verify_web_ui.py --team`，可用 `CHROME_BIN` 指定 Chromium。运行 `uv run --frozen python scripts/compare_ticket_review.py` 重做配对对照。目标集群的滚动升级、PVC 挂载与带真实模型的灰度仍待验证。[部署与对账](../deploy/README.md#团队委托的部署与对账)

## 1. 交付目标

用户在原聊天里委托“核对本批工单，列出证据不足或金额不符的记录，生成异常报告”。主助理负责交付，证据助理和核算助理并行处理同一批输入。用户可以关闭页面，次日回来处理一个待决问题，沿原会话取得报告并追溯每项异常。任一成员失败时，保留另一成员的有效成果。

首版选择企业内单用户、两名固定专业助理、一层分工和一个可重复验收的工单场景。专业助理按用户保留稳定角色、技能和工具配置，每次委托分配独立执行会话。跨租户团队、任意层级委派、云桌面、外部渠道主动接单另行排期。完成判据见第 7 节。

## 2. 架构决策与现状

| 当前实现 | 本次决策 |
| --- | --- |
| [会话受理](../src/super_agent/conversation.py)面向当前用户的通用助手，消息编号支持幂等，补充消息绑定活动 Run | 用户只与父 Run 交互。团队选项显式开启；旧请求走原路径。成员会话由服务端按已验证身份建立。 |
| [任务引擎](../src/super_agent/runs.py)管理截止时间、预算、等待、对账和交付；[任务存储](../src/super_agent/run_store.py)在同一事务写入版本与事件 | 父 Run 作为唯一交付记录。每个工作包另存派工记录，沿用一会话最多一个活动 Run 的约束。既有重试的 `data.parent` 和报告导出用的 `report_parent` 各保留原语义。 |
| AgentScope 包含建队、成员会话和团队消息；[聊天界面](../web_ui/frontend/src/pages/chat/ChatViewport.tsx)已有团队面板和成员审批 | 优先复用原生成员执行与审批。派工表记录业务验收，每个工作包只允许一种执行入口。先验证能否稳定取得成员 ID、终止回执和实际用量，再确定适配方式。 |
| [工作区管理](../src/super_agent/workspaces.py)在本地按 Agent 隔离，Docker/K8s 按会话隔离 | 本地按任务和成员建立产物目录，供可信单人开发使用。多用户环境用隔离工作区和受控文件接口。成员按清单读输入，主助理验收后发布。 |
| [运行配置](../src/super_agent/settings.py)默认总时限 4 小时，生产默认关闭长任务受理 | 为团队委托单设执行预算和自然时间截止点。保留现有单助理语义，部署时分别启用长任务与团队能力。 |

设计参考：DeepSeek 的工单和派工分离、事件唤醒与待人工决定面板适用于执行层；Grok Bot 的固定职责、跨会话身份和统一交付入口适用于产品层。二者的调度参数、宿主权限和运行环境均需按本项目约束实现。[DeepSeek 执行模型](https://github.com/deepseek-ai/dsh-superagent-prototype/blob/8c32a9dc5d72c033816c6a8110b37f40cf94fba4/docs/003-execution.md) · [Grok Bot 产品设计](https://grok.com/news/designing-grok-bot)

## 3. 一项委托如何执行

1. **受理。** 用户选择“团队协作”并提交资料。服务校验 owner、能力开关和输入，固定输入摘要、角色版本、技能版本与截止点。同一请求重放返回原 Run。
2. **拆分。** 主助理给出两个结构化工作包。证据助理输出工单号、判断、原文位置和引文；核算助理输出工单号、计算口径、输入值和复算结果。服务校验角色、范围和依赖后一次落库，分派独立成员会话。
3. **并行执行。** 成员只读取分配的材料并写自己的草稿。模型或工具需要用户批准时，沿原生成员审批链处理；父会话显示负责成员、动作和影响。等待期间其他独立工作继续。
4. **汇总。** 两份清单齐备后按工单号合并。程序校验输入版本、引用范围、算术、记录覆盖率及文件摘要；主助理解释差异和未知项。冲突无法用材料解决时，向用户提出一个具体问题并列出受影响记录。
5. **发布。** 用户批准后，主助理通过具有幂等回执的发布操作交付报告。父 Run 成功须同时满足必需成果已验收、发布回执已入库、按原会话能下载摘要一致的文件。失败、取消或过期时显示已完成项及待结清操作。

## 4. 持久化、调度与恢复

### 数据与事务

以下是拟新增的内部契约。复用现有 SQLAlchemy 元数据、运行事件和文件存储。

| 记录 | 最少持久化内容 | 一致性要求 |
| --- | --- | --- |
| 团队委托 | 父 Run 的 team 配置、计划修订、输入清单、期限、总预算和收口状态 | 计划与首批派工原子落库；以父 Run 版本做条件更新。 |
| 工作包 | 父 Run、稳定步骤键、输入修订、角色、依赖、验收条件、当前尝试及状态 | 唯一键为父 Run、步骤键、输入修订；禁止循环依赖，首版仅支持并行成员后汇总。 |
| 派工尝试 | 工作包、尝试号、成员 Agent/Session、派发操作号、持有者、租约代次、心跳、已预留用量、执行回执 | 同一工作包只接受当前尝试和代次的写入；重派新建尝试，保留旧回执供审计。 |
| 成果与发布 | 工作包、输入修订、存储引用、大小、SHA-256、证据位置、验收记录、发布操作号 | 文件先写暂存并回读校验，再提交索引；下载重新校验归属和摘要。发布操作号跨重启稳定。 |

成员状态从排队、执行、等待审批或外部结果进入待验收，再到通过、失败或取消。暂时性故障按限次退避重试；证据不足回到具体工作包补做。缺少外部写入回执时进入待对账。父任务用现有公开状态表达运行、等待和终态，团队阶段作为附加字段。全部必要成员交付后只唤醒一次汇总。事件序号按父 Run 单调递增，重复和迟到的成员事件按操作号去重。

### 并发与失败处理

- **领取与接管。** 同一 SQL 事务领取到期工作包、分配租约代次和预算、记录派发意图。事务外调用原生执行器。若在“发起调用”和“记录回执”之间崩溃，接管者先用稳定操作号查原会话或外部回执。仅在可证实尚未执行、或目标支持幂等键时重发。失去租约的执行器不能提交成果或批准发布。
- **等待与跨天。** 团队父任务的阶段决定是否消耗执行时间。成员等用户或外部结果时释放执行槽；另设覆盖整个委托的自然时间截止点。事件唤醒并用低频扫描补漏。把这两个时钟接入现有 `tick` 的超时判断，覆盖补充、暂停、重启和取消，避免父 Run 仍被旧的固定 4 小时时限提前结束。
- **预算。** 父任务统一计量主助理与所有成员的加权 token。派发前原子预留额度，为汇总保留份额；每次模型调用前检查，在可控范围内设置输出上限，按调用回执结算一次。未知用量保留预留并进入对账。费用耗尽时只允许结清，追加预算由用户在父会话处理。
- **补充与取消。** 用户修改口径后生成新修订，通过输入依赖找出受影响步骤，只复用摘要和口径仍匹配的成果。父任务取消先关闭新派发和发布，再中断在途会话、结清已发出的操作；外部效果无法判断时显示待核实。成员回传旧修订或迟到结果时只留审计记录。
- **权限。** 成员权限取当前用户授权、父任务范围和角色工具集的交集，服务端在工具调用和产物访问时复核。审批绑定成员会话、工具参数与输入修订。浏览器侧工具依赖在线客户端；首版离线工作选用服务端工具。已撤回权限、其他 owner 的凭据和私有记忆都不能随派工传递。

## 5. 接口与界面

| 入口 | 首版变更与契约 |
| --- | --- |
| `POST /assistant/messages` | 可选 `team_profile: "ticket-review-v1"`。未传时保留旧请求指纹；显式团队选项参与幂等计算。能力停用时前端隐藏选项，服务拒绝新团队请求并允许已有任务结清。 |
| `GET /runs/{id}`、`GET /runs/{id}/events?after=N` | 增加可选团队摘要与事件详情，含工作包编号、角色、阶段、尝试、输入修订、待决原因和产物引用。保留原字段与分页；断线先读快照，再从对应序号补读事件。 |
| `POST /runs/{id}/cancel`、`extend`、`recheck`；聊天中的 `reply_to` | 在父任务执行取消、追加预算、对账和补充。成员单独重试使用 `POST /runs/{id}/assignments/{step_id}/retry`，校验 owner、父版本、失败状态和请求编号。重复提交返回同一尝试，版本冲突返回 409。 |
| 成员回报与审批 | 使用服务端适配器接收原生回复和工具回执。外部客户端不能自行声明成员已交付。原生成员审批继续使用原消息和会话 ID；父会话将用户准确带到对应待决项。 |
| 聊天与交付 | 在现有 Run 活动区显示两名成员、进度、产物及需处理的问题；团队面板保留会话详情。仅在需要决定、出现阻塞或成果可取时提示。旧任务、窄屏、刷新后恢复以及终态下载均需覆盖。 |

联调示例：发送 `{"session_id":"<sid>","request_id":"review-001","text":"核对附件中的工单并列出异常","attachments":[{"asset":"<sha256>","filename":"tickets.csv"}],"team_profile":"ticket-review-v1"}`，期望 202 和唯一父 Run。服务在父任务下记录两个步骤；同一请求重放得到相同 ID。另一用户访问该 Run 或成果返回 404。

### 内置 Bot 头像

头像库共 20 款，均为纯白底的单只小动物。主助理默认使用柴犬，证据助理使用猫头鹰，核算助理使用松鼠。其余头像可供创建或编辑 Bot 时选择，图案仅表示成员身份，角色配置决定职责和权限。

每款使用一张 Visual Skills 图库动物图作参考，经 ImageGen 单独绘制为圆润、居中的头像，再以 512 × 512 无损 WebP 导出。统一使用不透明的白色（`#FFFFFF`）画布，四周留白；保留柴犬的立耳、猫头鹰的面盘、松鼠的卷尾等物种特征，使缩小后的默认头像仍可区分。下表链接对应参考原图。[图库](https://visualskills.dev/ip-as-logo) · [作者使用说明](https://github.com/s1dashu/ip-as-logo-skill/blob/6e808f31f30f6a358ccacc85cc145573de3f74a2/README.md)

| 预览 | 头像与稳定 ID | 建议角色与用途 | 图库参考 |
| --- | --- | --- | --- |
| <img src="../web_ui/frontend/public/bot-avatars/shiba-inu-2.webp" width="40" height="40" alt="柴犬"> | 柴犬 `shiba-inu-2` | **主助理（默认）** · 协调分工与交付 | [#3416 Shiba Inu](https://cdn.ipaslogo.com/logos/524d78d1e31e6829-shiba-inu-2.png) |
| <img src="../web_ui/frontend/public/bot-avatars/owl-4.webp" width="40" height="40" alt="猫头鹰"> | 猫头鹰 `owl-4` | **证据助理（默认）** · 定位原文与引文 | [#490 Owl](https://cdn.ipaslogo.com/logos/6dad62a08c5b99fb-owl-4.png) |
| <img src="../web_ui/frontend/public/bot-avatars/squirrel.webp" width="40" height="40" alt="松鼠"> | 松鼠 `squirrel` | **核算助理（默认）** · 核对数值与口径 | [#3441 Squirrel](https://cdn.ipaslogo.com/logos/74292dacaeb6a365-squirrel.png) |
| <img src="../web_ui/frontend/public/bot-avatars/koala-2.webp" width="40" height="40" alt="考拉"> | 考拉 `koala-2` | **知识整理** · 归类资料与索引 | [#556 Koala](https://cdn.ipaslogo.com/logos/79c4f888819fe8ac-koala-2.png) |
| <img src="../web_ui/frontend/public/bot-avatars/meerkat-2.webp" width="40" height="40" alt="狐獴"> | 狐獴 `meerkat-2` | **研究检索** · 探索外部资料 | [#563 Meerkat](https://cdn.ipaslogo.com/logos/1455769972434e82-meerkat-2.png) |
| <img src="../web_ui/frontend/public/bot-avatars/rabbit.webp" width="40" height="40" alt="兔子"> | 兔子 `rabbit` | **写作** · 起草报告 | [#3406 Rabbit](https://cdn.ipaslogo.com/logos/502a090ac55e3fa4-rabbit.png) |
| <img src="../web_ui/frontend/public/bot-avatars/fox.webp" width="40" height="40" alt="狐狸"> | 狐狸 `fox` | **编辑** · 删改与精简 | [#610 Fox](https://cdn.ipaslogo.com/logos/25cd9fb7b8a366d9-fox.png) |
| <img src="../web_ui/frontend/public/bot-avatars/chameleon-6.webp" width="40" height="40" alt="变色龙"> | 变色龙 `chameleon-6` | **视觉设计** · 制作配图 | [#3505 Chameleon](https://cdn.ipaslogo.com/logos/83cd21b6f8ba2618-chameleon-6.png) |
| <img src="../web_ui/frontend/public/bot-avatars/sea-turtle-3.webp" width="40" height="40" alt="海龟"> | 海龟 `sea-turtle-3` | **进度跟踪** · 关注期限与等待项 | [#611 Sea Turtle](https://cdn.ipaslogo.com/logos/146cfaa6d89c97be-sea-turtle-3.png) |
| <img src="../web_ui/frontend/public/bot-avatars/penguin-2.webp" width="40" height="40" alt="企鹅"> | 企鹅 `penguin-2` | **收件分流** · 整理来件 | [#3413 Penguin](https://cdn.ipaslogo.com/logos/430c8c7d449ffc9d-penguin-2.png) |
| <img src="../web_ui/frontend/public/bot-avatars/frog-3.webp" width="40" height="40" alt="青蛙"> | 青蛙 `frog-3` | **提醒** · 提示待决事项 | [#493 Frog](https://cdn.ipaslogo.com/logos/9c3174a25241c981-frog-3.png) |
| <img src="../web_ui/frontend/public/bot-avatars/hedgehog.webp" width="40" height="40" alt="刺猬"> | 刺猬 `hedgehog` | **授权协助** · 整理审批请求 | [#546 Hedgehog](https://cdn.ipaslogo.com/logos/8da943ed74f9bad7-hedgehog.png) |
| <img src="../web_ui/frontend/public/bot-avatars/duckling.webp" width="40" height="40" alt="小鸭"> | 小鸭 `duckling` | **测试** · 复核步骤与结果 | [#5011 Duckling](https://cdn.ipaslogo.com/logos/c412b4d91ebef05d-duckling.png) |
| <img src="../web_ui/frontend/public/bot-avatars/beaver-3.webp" width="40" height="40" alt="河狸"> | 河狸 `beaver-3` | **构建** · 组装交付物 | [#3495 Beaver](https://cdn.ipaslogo.com/logos/7810405fa305ee0a-beaver-3.png) |
| <img src="../web_ui/frontend/public/bot-avatars/ladybug.webp" width="40" height="40" alt="瓢虫"> | 瓢虫 `ladybug` | **缺陷跟踪** · 归集缺陷记录 | [#557 Ladybug](https://cdn.ipaslogo.com/logos/c0afd3973fc13123-ladybug.png) |
| <img src="../web_ui/frontend/public/bot-avatars/octopus-3.webp" width="40" height="40" alt="章鱼"> | 章鱼 `octopus-3` | **流程协作** · 衔接多个工作包 | [#566 Octopus](https://cdn.ipaslogo.com/logos/2ac36cb72275309d-octopus-3.png) |
| <img src="../web_ui/frontend/public/bot-avatars/baby-elephant-2.webp" width="40" height="40" alt="小象"> | 小象 `baby-elephant-2` | **归档** · 整理历史记录 | [#6741 Baby Elephant](https://cdn.ipaslogo.com/logos/b635a24562bb7660-baby-elephant-2.png) |
| <img src="../web_ui/frontend/public/bot-avatars/parrot.webp" width="40" height="40" alt="鹦鹉"> | 鹦鹉 `parrot` | **翻译** · 转换语言表达 | [#573 Parrot](https://cdn.ipaslogo.com/logos/35bd6023546799c6-parrot.png) |
| <img src="../web_ui/frontend/public/bot-avatars/fennec-fox-3.webp" width="40" height="40" alt="耳廓狐"> | 耳廓狐 `fennec-fox-3` | **监测** · 跟踪订阅信号 | [#656 Fennec Fox](https://cdn.ipaslogo.com/logos/76029942b8681e20-fennec-fox-3.png) |
| <img src="../web_ui/frontend/public/bot-avatars/red-panda-2.webp" width="40" height="40" alt="小熊猫"> | 小熊猫 `red-panda-2` | **入门引导** · 协助首次使用 | [#492 Red Panda](https://cdn.ipaslogo.com/logos/3e4a48ff9042c859-red-panda-2.png) |

**接入方式**。前端将选定图像随应用打包，使用稳定的 `avatar_id` 映射本地资源、中英文名称与来源。Bot 配置持久化所选 ID，改名、刷新及新建会话后保留。首次读取无头像的旧 Bot 时按角色默认值或固定通用头像显示；遇到未知 ID 或文件加载失败时回退到名称首字。相邻已有成员名时图像作装饰，单独出现时提供可读名称。

## 6. 开发顺序、分工与里程碑

排期假设为两名后端、一名前端、一名兼职测试或平台工程师。下表是工作量估算，阶段允许按依赖交叠；阶段 A 通过后用实测结果重估。单机试点目标为 4–6 周，多副本上线单独验收。

| 阶段 | 责任与依赖 | 可独立评审的交付及退出条件 |
| --- | --- | --- |
| A · 原生能力验证，2–3 天 | 后端、测试；先行 | 用确定性模型建队、派两名成员、取回结果；触发一次成员审批并中途重启。记录会话映射、用量、权限、取消、回执是否可查询。若原生派发无法可靠关联，改由项目调度器创建独立服务端会话，两个入口只启用一个。 |
| B · 存储与受理，3–5 天 | 后端一；依赖 A 的映射 | 更新 records、run_store、迁移入口及幂等受理。用旧库快照升级，两次执行迁移，旧消息重试与旧报告下载通过；两个副本竞争受理只产生一个父 Run。 |
| C · 派工与恢复，5–8 天 | 后端二、平台；依赖 A、B | 完成限流领取、执行器适配、唤醒、取消、预算、租约接管和待对账处理。单个成员失败、晚到结果、提交前后崩溃均留下可解释状态。 |
| D · 工单验收与发布，3–5 天 | 后端一、测试；依赖 B，与 C 并行 | 固定演示输入、预期异常、证据位置、复算器和发布回执；两个成员结果汇总成可下载报告。手工改动产物或换用旧输入时验收失败。 |
| E · 产品联调，4–6 天 | 前端、后端；B 后以契约样本开发，C/D 后联调 | 接入头像清单、角色默认值及创建/编辑选择器；扩展能力声明、API 类型、聊天活动区、中英文文案和浏览器回归；用户能在一个页面完成委托、补充、审批、查看报告和单步重试。 |
| F · 故障演练与灰度，3–5 天 | 测试、平台；依赖 C–E | 执行下列验收矩阵、单助理对照及回退演练。先内部用户，再按部署范围扩大，记录版本、配置、结果与未通过项。 |

## 7. 验收、评测与上线

| 场景 | 验证方法与通过条件 |
| --- | --- |
| 正确性 | 固定包含重复工单、缺失引文、金额冲突的样本，人工维护预期答案。检查每行分类、证据可定位、金额复算、输入全覆盖；必需项任一未通过即禁止发布。 |
| 恢复与并发 | SQLite 单机、真实 PostgreSQL + Redis 双 API 分别测试。关闭页面、重启 API、强停领取者，并在写成果或发布后丢弃响应；同一操作最多一份有效回执，已验收成员不被重跑。模拟跨日等待后恢复与自然期限到期。 |
| 权限与费用 | 两个 owner 尝试互读；成员申请超出角色范围的工具；待批期间撤权；两个成员同时争用最后预算。分别验证拒绝、正确的审批对象、无新增越权操作和逐调用账目。 |
| 控制与界面 | 重复发送、输入修订、仅失败成员重试、并行取消、刷新补事件、手机审批、原会话下载。后台等待时浏览器可离线；应用只提示一次相同待决项。 |
| 头像库 | 检查 20 个唯一 ID 各自指向一张不同的 512 × 512 白底动物头像；浅色与深色主题均保留白底。阻断图库域名后仍可切换头像；32 像素下核对三个默认角色的轮廓。浏览器回归覆盖键盘选择、保存后刷新、旧 Bot 回退以及团队面板与审批卡身份一致。 |
| 业务收益 | 同一模型版本、工单集、工具和总预算分别跑单助理与团队，各重复多轮。按任务配对比较异常检出率、错误报告数、证据覆盖率、端到端耗时、加权 token、人工介入次数。试点建议门槛为固定集正确性不退化、无重复发布，且耗时或人工介入至少一项改善；费用增量由产品负责人据实签收。 |

在现有 [Python 测试](../tests/test_core_runs.py)旁增加团队专项用例，在[浏览器验收脚本](../scripts/verify_web_ui.py)覆盖主链路。每批运行 `uv run --frozen pytest -q`、`uv run --frozen ruff check src tests scripts` 与 `pnpm --dir web_ui build`。双副本环境需提供 PostgreSQL、Redis 与共享存储；相关用例跳过时，该部署等级仍待验证。

**发布顺序**。先备份数据库及作业目录，运行迁移，再部署能识别新状态的所有副本，最后打开 `HARNESS_TEAM_RUNS`（默认关闭，依赖 `HARNESS_CORE_RUNS`）。旧数据按普通 Run 读取。首批优先新增独立表；涉及已有列或索引变更时提供显式版本迁移，不能依赖 `create_all` 更新旧表。

**观测与回退**。仪表盘按父任务和步骤跟踪受理至交付耗时、排队时长、等待原因、重试、待对账数量、预算及重复发布。日志记录关联 ID、修订、耗时和回执摘要。出现越权、重复发布或无法对账的费用时立即关闭新团队委托，保留兼容版本处理在途任务；待全部结清、旧版本读取已验证后回退应用。值班人员按父 Run → 工作包 → 尝试 → 外部回执定位故障，核实原操作后再恢复。

## 8. 首版之后

首批评测通过后，按实际瓶颈扩展。经常重复同一任务时，优先把已验收模板保存为例行任务，加入触发去重、时区和暂停；人工经常搬运外部消息时，再接入 GitHub 或飞书，分别验证来源身份、订阅范围及回复幂等；需要多个长期岗位时，再扩大助理名册、委派权限和角色记忆。每次扩展沿用同一组归属、成本、恢复和交付验收。
