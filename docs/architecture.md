# 研作 Agent Studio 架构与开发指南

研作是面向本地 Git 项目的多 Agent 开发工作台。用户创建专业成员、确认任务范围、审阅代码并批准交付。平台把每次执行绑定到确定的身份、代码版本、权限和测试条件，保留从需求到集成结果的证据。

本地业务状态由 Python 和 SQLite 管理。桌面端使用 Electron、Vue 3 和 TypeScript。需要真实模型时可配置 DeepSeek，离线样例和多数回归使用脚本适配器，无需模型账号。

## 系统分层

```mermaid
flowchart LR
    UI[Vue 桌面界面] --> API[Preload 固定接口]
    API --> Main[Electron 主进程]
    Main --> Bridge[Python 请求网关]
    Main --> Workers[对话、运行、交付和评价进程]
    Main --> Vault[本机凭据保管]
    Bridge --> Services[任务、身份、协作和备份服务]
    Workers --> Services
    Services --> SQLite[(SQLite 状态与审计)]
    Services --> Git[Git 仓库与独立 worktree]
    Services --> Evidence[本地证据文件]
    Workers --> Model[模型适配器]
```

| 边界 | 决策与职责 | 源码入口 |
| --- | --- | --- |
| Renderer 与 Preload | 界面呈现项目、独立会话、任务、Diff、审批与证据。Renderer 运行在隔离环境中，只能调用 Preload 明确暴露的方法 | [Vue 入口](../apps/desktop/src/App.vue)、[Preload](../apps/desktop/electron/preload.cts) |
| Electron Main | 校验窗口来源和请求，管理活动项目、生命周期、原生目录对话框、凭据及 Python 子进程 | [主进程](../apps/desktop/electron/main.cts)、[凭据保管](../apps/desktop/electron/vault.cts) |
| Bridge 与 Gateway | Electron 通过标准输入输出交换逐行 JSON。网关按固定方法标识分派，并校验请求和响应 | [Electron 后端客户端](../apps/desktop/electron/backend.cts)、[Python 网关](../agent_platform/gateway.py) |
| 应用和编排 | 管理身份、讨论、正式决策、任务依赖、分派和并发名额。运行前重新检查项目与成员的实际权限 | [项目与会话](../agent_platform/application.py)、[计划](../agent_platform/planning.py)、[编排器](../agent_platform/orchestration.py) |
| 执行和交付 | Harness 执行模型与工具循环。候选复验独立运行，交付服务管理精确审阅、提交、集成和事后复测 | [执行](../agent_platform/runtime.py)、[候选复验](../agent_platform/verification.py)、[交付](../agent_platform/integration.py) |
| 状态与证据 | SQLite 管理业务对象、约束、事务、检查点和审计。大证据通过受控引用保存，读回核对大小和摘要 | [存储和迁移](../agent_platform/storage.py)、[证据存储](../agent_platform/artifacts.py) |

Python 命令行通过同一组核心服务处理任务。新增桌面接口时，协议入口是 [`agent_platform/request_schema.py`](../agent_platform/request_schema.py)。它生成 Python 与 TypeScript 使用的请求、响应及进程消息契约。构建会检查生成文件是否与定义一致。

## 领域模型

| 对象 | 含义与关系 |
| --- | --- |
| Project | 对应已登记的 Git 仓库。项目拥有成员、会话、任务、权限和经批准的决策 |
| Agent | 项目成员及其稳定身份。初始化只建一个主架构师。其他成员由用户创建，同方向可以有多个实例。修改职责、边界或技能树会产生新配置版本 |
| Conversation / Discussion | 每名成员有独立持久会话。共享讨论保留参与关系和消息出处。提案通过明确审批后成为正式决策，原始讨论仍可追踪 |
| Task | 用户要完成的目标，包含范围、验收条件、负责人和依赖。一个 Task 可以经历多个 Run |
| Run | 一次尝试。绑定任务输入、身份版本、模型配置版本、相关权限和依赖证据。工作区和预算也随 Run 记录 |
| Operation / Checkpoint | 操作记录描述工具意图和结果。检查点保存执行位置、对话和工作区指纹，供中断后核对 |
| Delivery / Evaluation / Experience | 分别记录候选的提交与集成、对冻结证据的评价，以及由可信历史验证出的经验建议 |

身份与技能树用于匹配工作。实际工具权限由项目与成员策略共同约束，任务文件范围、允许的测试命令与交付审批还会单独校验。[权限实现](../agent_platform/policies.py) · [运行身份](../agent_platform/run_identity.py)

## 从需求到集成

```mermaid
flowchart TD
    Goal[明确开发目标与验收条件] --> Plan[计划、依赖与用户审批]
    Plan --> Run[分派并建立隔离 worktree]
    Run --> Verify[冻结候选并独立复验]
    Verify --> Review[查看 Diff 并批准候选提交]
    Review --> Queue[进入目标分支集成队列]
    Queue --> Combine[测试并审阅组合代码]
    Combine -->|批准集成| Post[复测已集成的准确提交]
    Combine -->|冲突| Rework[保留候选并返工]
    Post -->|通过| Done[任务完成]
    Post -->|失败| Rework
```

1. **计划与分派。** 架构师可以生成计划提案。用户确认范围和依赖后，编排器根据角色、技能、实际权限和项目名额分派。前置任务需要已有可核验的交付结果。缺少合适成员时会显示分派缺口。
2. **执行。** 每个 Run 使用独立 worktree。适配器组装完整的模型工具参数，Harness 校验后才执行受控读写、Git 查询或测试。一次 Run 内的写入按顺序记录。不同任务可并发执行，同一任务保有唯一写入预留。
3. **候选和复验。** 执行产物绑定工作区指纹与测试证据。平台在单独的代码副本中复验准确候选，再展示 Diff 并要求批准提交。Run 完成后，Task 仍处于待交付阶段。
4. **受控集成。** 候选按目标分支进入持久队列。平台先测试组合代码，再请用户审阅并批准。批准绑定候选、目标 HEAD、授权及审阅指纹。冲突会保留候选和记录，返工后重新审阅。集成后的准确提交通过复测，Task 才完成。

在 Windows 验收中，两名 Agent 并行修改了同一文件的同一行。先到的候选被接收，后到的冲突候选被保留并进入返工，最后的组合提交通过三项测试。这也是并行开发、串行集成和精确复验之间的实际边界。[协作架构决策](adr/0001-p4-collaboration-boundaries.md)

## 恢复、快照和上下文

- **重复请求与故障恢复。** 关键命令使用请求标识去重。执行工具前持久化意图，执行后保存结果与检查点。恢复先核对旧写入进程、Git HEAD、文件指纹和操作记录。已确认的操作沿用结果，无法确认的测试保留 `unknown` 并等待核对。用户修改引起的漂移会暂停执行。[检查点恢复](../agent_platform/recovery.py) · [执行与控制](../agent_platform/runtime.py)
- **上下文重建。** 长任务接近输入预算时，保留身份、已批准的项目事实、任务条件、必要操作和后续步骤。完整的历史和工具输出仍可通过证据引用或分页读取。当前输入上限按字符预算计算。[上下文处理](../agent_platform/context.py)
- **完整快照。** 快照保存平台数据库、已提交 Git 历史、任务 worktree 和证据依赖。用 `snapshot-create` 创建快照，`snapshot-verify` 核对清单，`snapshot-restore` 恢复到新目录并重建路径绑定。快照排除本机凭据以及尚未进入任务 worktree 的用户未提交修改。[快照实现](../agent_platform/snapshots.py)

## 独立评价与经验学习

**独立评价**绑定候选的源码、测试与审计快照。首先核对必需检查，包括任务测试及按项目配置要求的构建、类型或静态检查。通过后，专用进程读取冻结的证据副本，按需求、正确性、架构、验证和可维护性五个维度给出结论。父服务保存评价，执行 Agent 无权改写评分。代码或证据变化会使当前评价失效，申诉以追加复核保留原结论。[独立评价设计](adr/0002-independent-evaluation.md) · [服务入口](../agent_platform/evaluation.py)

**经验学习**从可信评价生成候选建议，记录来源、适用范围、前置条件和反例。通过验证并明确激活后，相关任务启动时才会取得建议。来源产生争议、失效或得到有害反馈时，可降级或停止使用。经验作为参考上下文交给 Agent，规则、权限和正式决策继续按各自的审批流程管理。[经验学习设计](adr/0003-learning-provenance.md) · [服务入口](../agent_platform/learning.py)

## 权限、凭据和平台范围

- 桌面接口提供固定请求和响应。模型只能选择平台暴露的工具，实际读写仍需通过路径与权限校验。技能描述、讨论内容和模型输出都属于输入数据。
- 桌面将模型密钥存入本机系统加密保管，只在需要时打开专用管道给模型进程。项目测试的环境和平台快照排除模型凭据。真实模型模式会把提示及相关证据发送给已配置的服务商。
- Git worktree 提供代码隔离。本机测试仍以当前账户执行，适用范围是用户信任的仓库和命令。Windows 使用 Job Object 管理受控测试进程树，POSIX 使用进程组。[进程实现](../agent_platform/native.py)
- Windows x64 已实测真实模型协作、冲突返工及项目恢复。r6b 便携版通过桌面启动、退出重开和同场景离线复验。Mac 提供本机预览构建和验收脚本，验收以实机报告为准。Linux 有 POSIX 执行分支，项目目前只提供 Windows 和 macOS 打包入口。[macOS 实机说明](macOS桌面复验说明.md)

## 开发和验证

### 体验一个离线任务

在仓库根目录用 Python 3.11+ 和 Git 运行。`demo-repo` 必须是新目录。Windows 中将 `python3` 换成 `py -3.11`。

```bash
python3 -B -m agent_platform --state work/demo-state demo --directory work/demo-repo
```

样例生成一个含已知缺陷的 Git 项目，用脚本适配器在独立工作区修复并独立复验。成功时返回 `run_state=completed` 和 `task_state=verifying`，此时可查看候选，原样例项目的代码仍保持初始版本。

如果 Windows 上的 Git 报告 `dubious ownership`，可将 `--state` 和 `--directory` 都指向能记录文件所有权的本机磁盘上的新目录。

### 桌面开发版

需要 Node.js 22.12+、Python 3.11+ 与 Git。首次安装会下载锁定的桌面依赖。从仓库根目录运行。

```bash
cd apps/desktop
npm ci
npm start
```

### 分平台使用与打包

| 平台 | 本地交付目录 | 使用方式 |
| --- | --- | --- |
| Windows x64 | `dist/windows/` | 解压便携 ZIP，在装有 Git 的电脑上运行 `AgentStudio.exe`。便携包内附 Python。需要重打包时，在已安装桌面依赖的 Windows 开发环境中，从仓库根目录运行 `py -3.11 -B scripts/package_windows.py --out dist/windows/AgentStudio-win32-x64 --archive`。 |
| macOS | `dist/macos/` | 解压构建源码包，在 Mac 上运行 `bash scripts/开始macOS验收.command`。脚本会为本机架构生成 `AgentStudio.app`，并将实测结果写入 `macos-acceptance.json`。 [macOS 构建与验收](macOS桌面复验说明.md) |

`dist/` 是本地交付目录。Windows 便携包约 160 MiB，超过 GitHub 普通文件的 100 MiB 限制。对外分发时可将各平台的产物作为 GitHub Release 附件，按文件名标明系统和架构。 [GitHub 大文件说明](https://docs.github.com/en/repositories/working-with-files/managing-large-files/about-large-files-on-github#distributing-large-binaries)

### 按模块验证变更

| 修改范围 | 验证入口 |
| --- | --- |
| Python 状态机、恢复、编排或权限 | 仓库根目录运行 `python3 -B scripts/run_python_tests.py`，Windows 使用 `py -3.11` |
| IPC 或 Worker 契约 | 修改 Python 契约源文件后，在 `apps/desktop` 运行 `npm run generate:requests`、`npm run build` 和 `npm run test:backend` |
| 桌面界面 | 在 `apps/desktop` 运行 `npm run build`，然后使用 `npm start` 检查修改涉及的界面和交互 |
| P4、P5、P6 完整场景 | 从仓库根目录运行 `scripts/verify_p4_collaboration.py`、`scripts/verify_p5_evaluation.py` 或 `scripts/verify_p6_learning.py` 的 `--help`，再按提示指定新的隔离目录 |

提交与恢复相关的贡献时，请说明目标状态、审批绑定的内容，以及失败或中断后应保留的证据。涉及模型的改动优先用离线适配器覆盖协议与状态。真实模型调用使用单独的配置和验收范围。
