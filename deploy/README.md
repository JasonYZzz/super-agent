# 部署与恢复

本目录提供 K8s API 双副本示例，使用企业提供的 PostgreSQL、Redis、OIDC、容器仓库和存储类。清单中的镜像名、资源请求与存储容量为起点。先用企业的测试环境核验工作区冷开、并发重挂和退出行为，再设置生产容量。

1. 使用仓库根目录作为构建上下文运行 `docker build -f deploy/Dockerfile -t super-agent-harness:0.1.0 .`。构建使用锁文件与 k8s extra。将已发布镜像摘要写入 API 与迁移作业两份清单。
2. 应用 `k8s.yaml` 准备命名空间、工作区专用账号、API 工作负载身份、命名空间级 RBAC 和基础配置。工作区账号关闭自动挂载服务账户 token。通过集群的准入、网络策略与卷配额控制工作区对外访问、Pod 权限和命名空间总资源；允许 API 与原生 MCP 网关间的必要通信。
3. 在 harness 命名空间通过现有密钥系统提供名为 `harness-connections` 的 Secret，包含 HARNESS_DATABASE_URL、HARNESS_REDIS_URL、HARNESS_DOWNLOAD_SECRET、HARNESS_OIDC_ISSUER、HARNESS_OIDC_AUDIENCE、HARNESS_OIDC_JWKS_URL。证书、密码和签名材料由环境注入。业务需要跨域 UI、共享文件或自定义存储类时，在同一部署中明确配置。ConfigMap 默认以 `HARNESS_ALLOWED_STDIO_COMMANDS: "[]"` 禁止新增 stdio MCP，并以 `HARNESS_TRUSTED_MCP_ANNOTATIONS: "[]"` 禁止 MCP 自报只读标注绕过审批；确有受信资源时按客户端名称和命令绝对路径精确放行。
4. 首次部署先提交 `migration-job.yaml`。升级时若集群中已有同名且完成的 Job，请为本次发布使用新的 Job 名称和目标镜像摘要。确认本次迁移 Job 达到 Complete 后再更新 API。该 Job 执行官方 Alembic 迁移，并创建包括 `harness_memory_note`、`harness_skill_archive` 在内的扩展表。AgentScope 2.0.13 还包含会话列表索引迁移，已有库必须先做可恢复快照再执行，不能只依赖 `create_tables`。未来变更扩展表字段需要附带显式版本迁移。
5. 再应用 `api.yaml`。两个 API 共享业务记录、总线和签名密钥，入口使用已配置的 HTTPS 网关，关闭 SSE 缓冲和下载地址查询串日志。清单中 /readyz 探针读取扩展表并访问消息总线，仅返回状态码；通过带测试身份的 /health 和一轮工具调用验收数据链路。需要定时任务时，使用单独的单副本调度角色开启 HARNESS_SCHEDULER，设置 Recreate 更新策略。
6. 使用两个不同租户、两条独立会话重复审批、下载和权限用例；同时从不同 API 访问同一会话。在真实集群验证同一 workspace_id 对应的 Pod/PVC、配额、TTL 回收和滚动升级，特别检查一台 API 关闭本地缓存时另一台仍在使用同一沙箱的行为。该项是双副本上线前的实测门槛。

## 故障定位与发布回退

- **报告写入或下载异常**。按 session_id 查 agent、workspace_id、report.published 日志及 SQL 回执。事务失败时客户端只看到已提交回执。若文件长度或 SHA-256 变化，下载返回 409。使用已验证的同一版本快照恢复对应文件，再次按原会话验签与下载。
- **卷缺失**。服务比较 SQL 记录和原卷标记。保留出错会话，按 workspace_id 找回原卷；恢复挂载后重开工作区并校验历史引用。K8s 模板保留 PVC。确认保留期和引用关系后由存储运维统一回收。
- **备份和恢复**。将 PostgreSQL、Redis 的持久化状态、工作区卷与签名材料安排在一致的恢复点。先在恢复环境停止接单和调度，再恢复数据、工作区与旧密钥，用原会话检查审批、报告与历史。SQLite 本地验收在所有进程关闭后复制数据库、目录和签名文件，独立启动并复核文件摘要。
- **升级与回滚**。保留旧镜像、依赖锁、Agent 配置、插件及数据库迁移版本。用新配置创建独立 Agent 做灰度，旧会话继续通过原 Agent ID 处理。回滚先将新流量切回兼容版本；涉及不兼容数据库变更时在隔离恢复环境验证快照恢复，不自动降级共享数据库。
- **观测**。以 owner、session、reply 和 operation_id 关联审批、用量、报告与任务事件。原生预算是单回复预算；租户账期收费与硬额度需要对接已有模型网关。开启原生 OTel 导出前在 Collector 配置允许导出的字段，避免把用户消息、工具参数或结果正文送入通用日志。

生产环境默认关闭长任务受理（`HARNESS_CORE_RUNS`）。若需要在多个 API 副本上开启，请先为所有副本挂载相同的持久化作业目录，并验证文件锁与故障接管。配置和恢复要求见[通用 Agent 与长任务](../README.md#通用-agent-与长任务)。

通用助手会话默认持续执行到交付，没有任务级的 token 预算（`HARNESS_RUN_POLICY=autonomous`）。需要硬额度的部署应设为 `capped`、显式写出 `HARNESS_RUN_*` 预算，或在与模型网关对接的租户额度上执行上限。模型窗口由上下文引擎按模型路由管理，整份长回执保存在 `HARNESS_DATA_DIR/core-runs/observations`；`HARNESS_CONTEXT_ENGINE=false` 可回到框架自带的压缩，不需要数据库变更。

Docker 单机试点可使用 `uv sync --frozen --extra docker`，设置 HARNESS_WORKSPACE=docker，并让 Docker 守护进程和 API 看到相同的持久根目录。节点本地目录需要固定调度或配套的存储恢复流程。


## 助理委托与日程

使用 `HARNESS_CORE_RUNS=true` 开启新委托。OpenAPI 的 `x-harness.role_delegation` 表示支持角色原会话跟进。升级全部 API 副本后再更新前端；升级前结清需要旧来源重新授权的任务。保留 SQL 数据、工作区卷、签名密钥和 `HARNESS_DATA_DIR/core-runs`，以便查阅既有交付或恢复在途执行。停用新委托后仍可查询与下载已有结果。

日程由单一调度所有者执行。配置 `HARNESS_SCHEDULER=true` 的实例可从任务创建日程，复核新日程的模型、权限和材料访问范围。配置详情见[运行设置](../README.md)。
