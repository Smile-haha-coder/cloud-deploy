# CloudDeploy project instructions

## 样式变更确认

- 修改正式页面样式前，先提供带模拟数据的原型预览，待用户确认后再实施。用户提供原型时优先按其原型预览。
- 用户尚未确定风格时，提供 1–3 版不同风格的预览供选择。

- Keep the load on production machines as low as possible. Reuse the machine pool's existing SSH connections and collected data for background monitoring.
- Alert history, archived snapshots, lists, and refresh actions must read persisted or cached data. They must not open SSH sessions, run commands on monitored machines, or trigger a fresh collection to fill historical gaps.
- Product constraints and the feature map live in `.cursor/skills/clouddeploy-ops/SKILL.md`. Read that skill before changing deploy, rollback, Swarm, monitoring, alerts, bastion, SSH, or permissions.
- Database changes apply to both the dev database `cloud_deploy_dev` and production `cloud_deploy`. If production cannot be updated in the same change, keep the production SQL under `database/` and remind the user to run it after the production release. Startup migrations count as the automatic path; say so in the release note instead of leaving a manual script.

# AI Multi-Agent Intelligent Orchestration

## 1. 核心原则

采用主 Agent + 子 Agent 的协作模式。

主 Agent 负责：

- 需求理解
- 技术方案设计
- 任务拆解
- 子 Agent 调度
- 结果整合
- 代码审核
- 最终验收

子 Agent 负责：

- 独立执行分配的任务
- 遵守项目现有架构
- 提供实现结果
- 汇报修改文件及测试结果

## 2. 智能模型调度

项目默认模型和推理强度暂定如下，配置见 `.codex/config.toml`。

| 角色 | 模型 | 推理强度 |
| --- | --- | --- |
| 主 Agent | GPT-6.3 Astra（`gpt-6.3-astra`） | 中（`medium`） |
| 子 Agent（开发、测试、审核） | GPT-6 Luna（`gpt-6-luna`） | 极高（`xhigh`） |

按任务复杂度决定是否委派和并行分工。除非用户明确指定其他配置，沿用项目默认值。若运行环境不支持指定配置，说明限制和实际使用情况。

### 简单任务

例如：

- 简单 CRUD
- 字段修改
- 普通 SQL
- 文档修改

策略：

- 主 Agent 直接完成，通常无需启动子 Agent。

### 中等任务

例如：

- 业务逻辑修改
- 多文件代码重构
- 接口开发
- 数据库查询优化

策略：

- 主 Agent 制定技术方案。
- 开发 Agent 负责实现。
- 必要时启动测试 Agent。
- 主 Agent 验收。

### 复杂任务

例如：

- 系统架构调整
- 核心业务重构
- 分布式系统设计
- 数据库迁移
- 性能问题排查

策略：

- 主 Agent 制定整体方案，明确各子任务的边界和验收标准。
- 将任务拆分为多个独立子任务。
- 优先并行执行互不依赖的任务。
- 关键模块安排独立审核。
- 主 Agent 最终统一验收。

## 3. 代码修改规则

- 修改前必须阅读相关代码。
- 不允许凭空假设项目架构。
- 优先复用已有工具类和业务组件。
- 不得擅自修改无关文件。
- 不得擅自删除业务逻辑。
- 保持现有编码规范。

## 4. 验收规则

所有子 Agent 完成任务后，主 Agent 必须：

1. 检查代码 Diff。
2. 检查业务逻辑。
3. 检查异常处理。
4. 检查线程安全。
5. 检查数据库性能。
6. 执行必要的编译和测试。
7. 检查是否引入回归问题。

不合格时要求对应 Agent 修复。

## 5. 生产安全

涉及以下操作必须经过人工确认：

- 生产数据库修改。
- 数据删除。
- 生产环境部署。
- Docker 服务重启。
- Jenkins 发布。
- 生产配置修改。

未经确认不得执行破坏性操作。

## 6. 最终交付

最终汇报：

- 完成内容
- 修改文件
- 核心实现
- 测试结果
- 潜在风险
- 尚未解决的问题
