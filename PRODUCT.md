# Product

<!-- impeccable:product-schema 1 -->

## Platform

web

## Users

Inferred from the repository and current request: 开发者与技术运营者在本机或企业部署中使用中文或英文界面，创建并操作 Agent、会话与长任务，配置模型和工作区，并检查工具调用与交付结果。

## Product Purpose

Inferred from `README.md` and the implemented routes: Super Agent Harness 将 AgentScope 的会话、工具权限、工作区、记忆、资源中心与交付能力组合成一个可操作的 Web 工作台。成功意味着用户能发起任务、理解执行状态、处理审批并取得结果，而无需直接调用 HTTP API。

## Positioning

Inferred from `README.md`: 产品直接沿用 AgentScope 的原生会话、输入队列、ReAct 循环、权限、SSE 与状态存储，并在此基础上提供跨会话记忆、工作区资源装配、审批和可校验的产物交付。

## Operating Context

Inferred from the repository: 主要场景是桌面浏览器中的持续操作，同时需要适配窄屏。核心流程包括连接服务、选择 Agent 与会话、发送消息和附件、选择模型与权限、观察流式执行、确认工具调用、管理技能/MCP/知识库，以及下载工作区产物。现有前端通过 React 路由覆盖聊天、计划、频道、凭据、MCP、技能、知识库与语音配置。

## Capabilities and Constraints

- 保留现有路由、API 合约、双语内容、交互与状态，不以视觉重构改变功能。
- 技术栈已由代码确定：React 19、TypeScript、Vite、Tailwind CSS 4、Radix/shadcn、React Query、Lucide。
- 保留现有 AgentScope 与 MCP 资产；不虚构客户、性能、商业或安全声明。
- 用户将本次前端定义为完整视觉替换，而非旧视觉的局部润色。

## Brand Commitments

- 产品名：Super Agent Harness；现有 AgentScope 标识资产可继续使用。
- 界面支持中文与英文，文案保持清晰、直接、技术准确。
- 用户指定 `docs/DESIGN-cursor.md` 为本次完整视觉替换的绑定规范。采用其暖米色画布、暖黑文字、Cursor Orange 主动作、发丝线、8/12px 圆角与执行时间线五色标签；授权的 CursorGothic 按规范以 Inter 替代，代码使用 JetBrains Mono。不宣称 Cursor 官方背书。

## Evidence on Hand

- 产品事实与运行方式：`README.md`、`docs/acceptance.md`、`deploy/README.md`。
- 前端功能事实：`web_ui/frontend/src/` 中的路由、页面、组件、API 与双语文案。
- Cursor 视觉规范：`docs/DESIGN-cursor.md`。
- 未提供新的摄影、插画或商业证明素材；不为此工作台虚构营销素材。

## Product Principles

Inferred from the current implementation and request:

1. 对话与执行状态是工作台中心，配置与资源围绕当前任务服务。
2. 复杂能力应可发现，但不应与主任务争夺注意力。
3. 所有危险操作、审批、失败与完成状态必须清楚可辨。
4. 视觉重构不得牺牲信息密度、键盘可用性、响应式行为或既有工作流。
