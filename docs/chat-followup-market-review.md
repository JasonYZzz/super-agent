# 助理交付报告后，下一步怎么做？

Super Agent 竞品研究与方案复审 · 2026-12-14 · 桌面 Web 和桌面客户端

**建议决策**　由助理在原会话中理解问题、执行工作、接收补充并验证交付。用户直接说想改哪里。文件卡仅用于预览和下载，只有指代不清才在原对话追问。

[第三版技术方案](./chat-followup-design.md) · [新版交互原型](./chat-followup-prototype.html)。实证部分与设计建议分开说明。第三版取消全部专用跟进与修改入口，业务代码的实现范围见技术方案。

## 1. 证据范围

初版来自本项目的实际故障排查、隔离浏览器复现和既有 Run、报告回执、修订、日程接口。设计中提出的操作面板、派生接口和验收规则由本项目推导。没有证据表明某家厂商原样采用整套方案。

选样分两层。按 [Similarweb 2026 年 11 月全球 AI 聊天与工具网站访问排名](https://www.similarweb.com/top-websites/ai-chatbots-and-tools/)，前四为 ChatGPT、Gemini、Claude、DeepSeek。按 [QuestMobile 2026 年三季度报告](https://www.questmobile.com.cn/research/report/2112396781593624578/)，9 月豆包、千问、DeepSeek 活跃用户规模分别为 4.19 亿、1.58 亿、1.23 亿；AI 办公中 WorkBuddy 合计活跃用户规模为 3235.3 万。再选择与本项目功能接近、公开文档较完整的 Kimi Work 和 Manus。

网站访问、移动应用活跃规模、办公产品活跃规模不可横向相加。主站排名不能证明某项桌面功能的使用率。以下记录来自厂商帮助、发布日志、开发接口和源码，本次没有逐个登录商业产品。地区、套餐和灰度版本会影响实际入口。公开 API 只证明厂商对开发者提供的行为，无法证明其内部数据库或前端使用同一个接口。

## 2. 从开始工作到修订文件

| 产品 | 可核验的设计 | 对本项目的启发 |
| --- | --- | --- |
| ChatGPT Work | 桌面端可选 Chat 或 Work，项目内可从项目上下文发起 Work；执行中可查看进展、回答问题、调整方向，交付后在同一聊天提出修改。[使用说明](https://help.openai.com/en/articles/20001275-chatgpt-work-and-codex) · [官方发布](https://openai.com/index/chatgpt-for-your-most-ambitious-work/) | 区分入口有先例。官方流程不足以证明在一个会话中可随时双向切换。 |
| Gemini Tasks | 输入框下选 Task，输入目标并提交；执行中在原线程补充。顶部进度标记打开工作面板，含步骤、文件和日程。地域与账号受限。[任务说明](https://support.google.com/gemini/answer/17094507?hl=en) | 借鉴顶部查看和底部补充。专用 Task 入口不能直接推导为持久的会话偏好。 |
| Claude | 新体验合并 Chat 与 Cowork，可直接提问或委托工作。支持中途调整、编辑交付物与安排周期工作。按套餐、管理员设置和账号逐步推出，本地工作有设备在线条件。[合并说明](https://support.claude.com/en/articles/16761823-claude-cowork-and-chat-are-one-claude) | 选择模式不是必经步骤。若能通过一个执行入口保障不同请求的行为，再考虑隐藏模式。 |
| 腾讯 WorkBuddy | 以任务对话组织上下文。执行中消息可排队或引导当前轮；完成后可直接要求修改。下一步建议可填入输入框，用户确认后发送。[新建任务](https://www.codebuddy.cn/docs/workbuddy/From-Beginner-to-Expert-Guide/Function-Description/Task-Bar) · [任务对话](https://www.codebuddy.cn/docs/workbuddy/Conversation) · [任务管理](https://www.codebuddy.cn/docs/workbuddy/Task-Management) | 借鉴原对话直接调整结果与运行中补充。首版不挂常驻建议。 |
| 千问办公 | 在同一任务对话澄清、排队和修改。任务监控展示计划、工具与产物。交付后直接要求加列、排序等。定时触发另开独立对话。[桌面工作流](https://qwenwork.cn/docs/getting-started/desktop-workflow) · [定时任务](https://qwenwork.cn/docs/desktop/scheduled-tasks) | 最接近报告修订场景。对话、文件卡与右侧监控可以相互定位。 |
| Kimi Work | 可用斜杠命令设置目标、验收检查和限制。发布记录中有输入框上方进度、右上摘要面板和选中 Markdown 等文档内容进行修改。[入门指南](https://www.kimi.com/academy/kimi-work-getting-started) · [发布日志](https://www.kimi.com/help/kimi-work/release-notes) | 对长任务单独提供目标和验收要求。预览对象可以作为线索。用户在对话中即可提出修改。 |
| DeepSeek Harness | 桌面端支持后台执行及本地文件读写；官方发布记录给出会话状态面板、后台任务和完成未读提醒。[桌面端](https://deepseek.com/download/) · [官方发布记录](https://github.com/deepseek-ai/deepseek-harness/releases) | 用户离开当前页面后仍要能找到结果。后台执行不等同于关机后继续。 |
| Manus | 帮助中心注明可以从 Chat 进入 Agent，不能在该方向上直接切回；输入框菜单可显式选 Chat。[模式说明](https://help.manus.im/en/articles/17768086-what-are-the-differences-between-chat-mode-and-agent-mode) | 同名的模式切换也可能改变整个任务的语义。不能把它当作双向开关的同款案例。 |

**场景补充**　[Gemini Deep Research](https://support.google.com/gemini/answer/15719111?co=GENIE.Platform%3DDesktop&hl=en-pf) 允许在研究前修改计划并明确启动，结束时通知；[Gemini Canvas](https://support.google.com/gemini/answer/16047321?co=GENIE.Platform%3DDesktop&hl=en) 支持选中文本、借助提示修改和查看前后版本。两项能力分开取证，不能据此推断每份研究报告自动拥有 Canvas 版本历史。[ChatGPT 的日程说明](https://help.openai.com/en/articles/10291617-scheduled-tasks-in-chatgpt) 也明确日程有确认和管理入口，项目内建立的日程存在项目文件访问限制。因此不能把「此刻修改」和「以后定期更新」共用一个含糊的开关。

## 3. 公开实现给出的边界

| 证据 | 公开行为 | 本项目采用方式 |
| --- | --- | --- |
| [Codex Python SDK](https://github.com/openai/codex/blob/main/sdk/python/src/openai_codex/client.py) | thread/resume 恢复会话，turn/start 开始一轮，turn/steer 携带 expectedTurnId | 保留 session 和 Run 两层，补充锁定用户看到的活动 ID，过期后保留草稿，禁止自动改投 |
| [Manus 发送消息](https://open.manus.im/docs/v2/task.sendMessage) · [生命周期](https://open.manus.im/docs/v2/task-lifecycle) | 运行时区分打断、引导和排队；主执行停止时仍可能有后台工作；用户答复和动作审批走不同协议 | 首版仅展示实际支持的补充与排队。标记「已收到」和「已送入下一轮」，不承诺即时生效。确认操作保留专门入口 |
| [Manus 任务引用](https://open.manus.im/docs/v2/task-references) | 可按 ID 引用其他任务，按需查对话和文件。引用不可用时存在仍继续执行的情况 | 按需读回可信材料。对指定原文的修改，来源无法验证时必须停下并提示 |
| [豆包应用插件开发文档](https://open.doubao.com/apps-plugin/docs/backend-development/multi-task) | 远程任务有业务 ID、平台任务 ID 和进度更新协议，重试复用业务 ID | 沿用 request_id 幂等与 Run ID 状态追踪。此证据只覆盖插件，未把它当作豆包客户端界面证据 |

**关键区别**　一个用户可见的工作目标可以经历多次执行。界面保持同一上下文，不要求已终结的数据库行重新进入 running。各产品的 task、thread、turn 语义不同，不能按名词直接映射。

## 4. 第三版评审结论

第一版将跟进做成显式流程，第二版又要求用户通过卡片选择报告。两者都把原本可以从上下文得到的信息交给用户重复提供。公开文档能证明许多产品允许原会话继续工作；没有充分依据把某个执行开关、文件修改按钮或派生表单定为必经步骤。

| 观察 | 决策 | 验证方式 |
| --- | --- | --- |
| 同一对话可以由问答过渡到多步工作 | 移除执行方式选择和专用跟进按钮 | 从空闲状态直接发消息，追问不引起写入 |
| 交付后可以直接要求调整 | 助理按消息与可信材料定位目标，用户无需先点文件 | 从原会话输入「把五项写进报告」，查看新旧版本 |
| 运行中的新消息有不同生效时点 | 接收与送入执行分开反馈，保留中止与原生队列能力 | 执行期间补充、结束前写草稿、恢复后核对 |
| 复杂工作可以查看步骤和交付 | 过程在原会话按需展开，文件在产物区直接阅读 | 验证短回答无管理负担，长工作能查看进度 |
| 周期工作需要可控的执行环境 | 只有用户提出周期需求时才展示日程草稿 | 未保存不触发，单次修改不升级为监控 |

**技术差距**　当前运行工具查看历史结果主要依赖 result.delivery，而实际盘点报告使用 publish_report，历史摘要还可能被压缩。应补齐可信材料索引和按需读取，再复用 request_details 与 reply_to 处理歧义。设计见[技术稿第 5 节](./chat-followup-design.md)。

## 5. 试点建议

让用户在未说明控件位置的情况下完成四件事。解释为什么五项未核实，将五项加入原报告，另做独立清单，以及在两份文件都存在时调整指定文件。记录用户重述背景的次数、额外点击、助理不必要的追问和实际交付是否正确。与现有工作台对照，不能把厂商排名当成本产品的可用性结论。
