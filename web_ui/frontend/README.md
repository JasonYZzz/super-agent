# Super Agent Harness 前端

聊天界面使用 React、TypeScript 和 Vite。浏览器直接连接用户在连接页填写的 Python API。开发聊天、审批和工作区功能时，只需启动 Python 服务和 Vite。`web_ui/backend/` 是随上游示例保留的 Express 服务。

## 本地开发

准备 Node.js 24 和 pnpm，在仓库根目录按[本地启动说明](../../README.md#在本机运行)准备示例数据，并执行终端打印的 API 启动命令。另开终端运行 `./scripts/start_web_ui.sh`。脚本按锁文件安装依赖，在回环地址的 5173 端口启动 Vite。打开页面后填写服务地址 `http://127.0.0.1:8000`。

## 代码位置

助理名册、建队、任务中心与交付记录在 `src/pages/workbench/`。原生团队会话和持久 Run 的路由边界见[技术评审](../../docs/bot-design.html#architecture)。

| 目录                                      | 修改场景                                 |
| ----------------------------------------- | ---------------------------------------- |
| `src/pages/chat/`、`src/components/chat/` | 聊天布局、消息流、输入框和工具入口       |
| `src/api/`、`src/hooks/`                  | HTTP 请求、会话状态和数据查询            |
| `src/i18n/locales/`                       | 在 `zh.json` 和 `en.json` 中维护界面文案 |
| `src/assets/`、`public/`                  | 随组件导入的图片、静态文件和字体         |

## 构建与验证

以下命令从仓库根目录运行，依赖由启动脚本安装。

- `pnpm --dir web_ui build:frontend` 执行 TypeScript 检查并生成前端构建产物。
- `pnpm --dir web_ui build` 构建前端和示例后端。
- `pnpm --dir web_ui format:check` 检查工作区 Prettier 格式并运行前端 ESLint。

在本人角色或团队负责人会话直接粘贴会议材料。任务中心按负责人筛选，交付记录收录文字结论和文件，在原会话发消息即可提出修改要求。启用调度后可以从交付打开日程草稿。

修改聊天交互后，保持 Vite 运行，按[浏览器回归步骤](../../README.md#本地-web-ui)验证审批、刷新后的历史消息与报告下载。
