# 研作 · Agent Studio

研作是一个面向本地 Git 项目的多 Agent 开发工作台。你可以让一名 AI 成员修 Bug，另一名补测试，再亲自查看改了什么、测试有没有通过，决定哪些代码可以合进目标分支。

项目打开后会有一名架构师。你可以和它讨论需求，再按需要添加成员、定职责和分任务。每次执行都有自己的 Git 工作区，多个任务可以同时推进。

## 从分工到交付

1. **定好任务。** 选定负责人，写清要做什么、能改哪些文件、需要跑哪些测试。有前置工作时，可以设置任务依赖。
2. **分开修改。** 每次执行都在独立的 Git worktree 中进行。你可以在桌面上查看进度、测试输出和代码差异。
3. **审阅后合入。** 候选改动通过复验后，由你审阅。同一目标分支上的候选依次排队。研作先测试合在一起的代码，等你批准后再合入，并复测最终提交。

两个成员碰巧改了同一行？研作会保留双方的改动，并将冲突任务退回返工。这个场景已在 Windows 上用真实模型验证过。 [架构与工作流程](docs/architecture.md#从需求到集成)

任务中途停止时，研作会用保存的操作记录核对代码和测试状态。已经确认的操作会沿用结果，状态不明的测试会留给你核对。你也可以针对具体版本发起独立评价，把验证过的经验留给后续类似任务参考。 [中断恢复](docs/architecture.md#恢复快照和上下文) · [独立评价与经验学习](docs/architecture.md#独立评价与经验学习)

## 快速体验

### 先跑一个离线示例

准备 **Python 3.11 或更高版本**和 **Git**，在仓库根目录运行。示例会新建一个小型 Git 项目，在独立工作区修复一个预设的加法错误并运行测试。全程无需模型账号或 API 密钥。

**Windows PowerShell**

```powershell
py -3.11 -B -m agent_platform --state work/demo-state demo --directory work/demo-repo
```

**macOS / Linux**

```bash
python3 -B -m agent_platform --state work/demo-state demo --directory work/demo-repo
```

看到输出中的 `run_state` 为 `completed`、`task_state` 为 `verifying`，就表示修复候选已通过复验，正在等待审阅。再次体验时，为 `--state` 和 `--directory` 指定新的目录。

### 打开桌面端

桌面端还需要 **Node.js 22.12 或更高版本**。从仓库根目录运行：

```bash
cd apps/desktop
npm ci
npm start
```

打开应用后，选择一个已有的 Git 仓库。在「模型与权限」里配置 DeepSeek，再到「独立会话」讨论需求，或到「任务记录」创建代码任务。真实模型请求会把任务相关内容发送给已配置的服务商。测试命令会在本机执行，适合用于你信任的仓库。

## 平台状态

| 平台 | 当前情况 |
| --- | --- |
| Windows x64 | 便携版已通过启动、退出重开和任务交付验收。解压后运行 `AgentStudio.exe`。 |
| macOS | 提供构建源码包。用 Mac 生成本机架构的 `.app`，桌面实测结果待核对。 |
| Linux | 执行层包含 POSIX 实现，桌面目前提供源码开发入口。 |

Windows 和 macOS 的打包文件分别放在项目的 `dist/windows/` 和 `dist/macos/`。 [分平台使用与打包](docs/architecture.md#分平台使用与打包)

## 了解实现

桌面端使用 Electron、Vue 3 和 TypeScript。任务编排、执行和交付由 Python 处理，SQLite 保存任务、会话、操作记录和检查点。模型调用通过适配器接入，离线示例使用可复现的脚本适配器。 [架构与开发指南](docs/architecture.md) · [开发验证入口](docs/architecture.md#按模块验证变更)

## 许可证

项目源码目前供审阅，许可证待定。
