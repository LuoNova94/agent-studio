# macOS 桌面复验说明

2026-11-25。已准备单独的 Mac 验收源码包、`.app` 构建脚本和验收入口。当前 Windows 机器只核对了交接包及本地可验证的部分。macOS 构建和实测结果由实机验收生成。

## 在 Mac 开始验收

在 Mac 解压交接包。准备 Git、Node.js 22.12 或更高版本、Python 3.11 或更高版本，以及 macOS 命令行工具 `lipo` 和 `codesign`。使用本机原生架构的 Node 和 Python，在交互式终端进入解压后的根目录后运行：

```bash
bash scripts/开始macOS验收.command
```

脚本使用既有 `package-lock.json` 安装项目依赖，运行离线回归、Electron 来源边界及本机 Keychain 检查。`.app` 构建采用匹配本机架构的预构建 Electron 和固定版本 Python 运行时。首次构建需要下载依赖和 Python 运行时。验收使用单独的临时工作区和测试凭据，模型请求数为 0。

使用专门的 Mac 实机验收交接包时，包内附有一份 Windows 合成快照。脚本会核对文件权限、恢复的 Git HEAD 和 SQLite 外键，运行 3 项组合测试，并写入 `macos-acceptance.json` 的 `windows_snapshot_restore` 字段。通用源码包省略该样例，仍可构建应用并执行本机桌面验收。

终端会显示本轮证据目录，并两次打开同一个验收工作区。按提示查看项目与任务，使用 `Command-Q` 退出应用，再按终端提示确认。同一目录中的 `macos-acceptance.json` 和命令日志记录每项结果。完成后提供该 JSON 和失败项的日志即可核对总验收。

## 单独构建与诊断

```bash
python3 -B -m unittest discover -s tests -v
cd apps/desktop
npm ci
npm run build
npm run test:backend
npm run test:vault:os
npm run test:boundaries
npm run test:permissions
npm run launch -- --data-dir="/absolute/path/to/new-acceptance-profile"
cd ../..
python3 -B scripts/package_macos.py --out "$HOME/AgentStudioAcceptance/local-build/AgentStudio.app"
```

`launch` 是真实 `package.json` 中的开发入口；前一步 build 必须成功。启动参数也可直接传给本机已安装的 Electron。`test:vault:os` 只用受控测试密钥，不产生供应商费用。若系统 Keychain 要求本人验证，应由用户处理；不能把拒绝或未处理的提示记为通过。

## 必须采集的实际证据

- 实际窗口打开可信中文/含空格路径 Git 仓库，初始化一个架构师；创建同方向多个成员，修改/交接/归档及跨项目拒绝，关闭重开原身份与独立对话不变。
- Keychain 异步加密可用性、原密文跨独立进程读取、缺少本机凭据时恢复后重新连接；只记录布尔值、版本及错误码。系统未要求轮换时，应分别记录自然检查与受控提示的测试范围。
- POSIX 锁、进程组、父进程退出、测试后代残留，以及模型/运行/交付 Worker 的关闭与未知状态核对。不能将 Windows Job Object 测试替代这些结果。
- 真实暂停/恢复、低预算上下文重建、完整 Diff 与两次单独批准交付；代码与状态快照在不同平台恢复后的 Git HEAD、文件模式、大小写冲突、身份/会话/操作引用与 FK 一致性。
- `Store` 的 WAL/FULL/fullfsync 实际设置及外部终止验收。配置和进程 kill 均不证明物理断电耐久；如做断电模拟，记录 VM/文件系统/刷盘能力和故障注入范围。

新的复验目录可分别传给 `scripts/accept_recovery.py`、`scripts/accept_delivery.py`、`scripts/accept_durability.py` 的 `--directory`。这些脚本会保留各自的故障注入与恢复证据。

## 本地预览包与运行时

macOS 构建脚本创建适用于当前 Mac 架构的 `AgentStudio.app` 和同目录的 `AgentStudio.mac-build.json`。应用以 `Contents/Resources/python/bin/python3` 启动后端进程。脚本核对上游 Python 压缩包 SHA-256、核对二进制架构、运行包内导入检查，并为本地运行做临时签名及验证。项目仍使用系统 Git。

构建脚本同步设置 `CFBundleExecutable` 与主程序名称，让 Electron 主进程使用包内资源路径。 [Electron 45.2.3 的打包判定](https://github.com/electron/electron/blob/v45.2.3/shell/browser/api/electron_api_app.cc#L903-L932)

若网络受限，可以在可访问上游的网络取得对应架构的固定压缩包，再向 `package_macos.py` 传入 `--python-archive`。实现以实机结果为准。开发者签名、公证和对外发布属于分发阶段。 [Electron 应用资源布局](https://www.electronjs.org/docs/latest/tutorial/application-distribution/) · [Python 运行时固定发布](https://github.com/astral-sh/python-build-standalone/releases/tag/20261110) · [Apple 本地签名说明](https://developer.apple.com/documentation/technotes/tn3127-inside-code-signing-requirements/)
