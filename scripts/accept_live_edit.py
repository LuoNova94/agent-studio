"""Rerun the previously stalled output-budget task with durable local edits."""
import os
import sys

os.environ.setdefault("CODING_PLATFORM_ACCEPTANCE_CASE", "20261110-large-edit-100k")
import accept_live_context as live

live.BUDGET = 100000
live.MIN_REBUILDS = 1
live.WRITABLE = ["agent_platform/cli.py", "agent_platform/runtime.py", "agent_platform/models.py"]
live.BASELINE_SNAPSHOT = live.ROOT / "work" / "live-context-20261110-large-edit-100k" / "snapshot"
live.ARGV = [sys.executable, "-B", "-m", "unittest", "discover", "-s", "tests", "-p", "test_output_budget.py", "-v"]
live.GOAL = (
    "完成此前因整文件替换而停滞的同一任务：本项目模型输出预算的命令行与持久化支持。"
    "run 和 demo 新增 --max-output-tokens，默认 2000，允许整数 1—32768，拒绝 bool、非整数和越界值；"
    "Harness.start 接受同名 max_output_tokens 配置，在创建 Run 前验证，以追加事件保存，不修改 SQLite Schema。"
    "execute 和 resume 必须从 Run 已保存配置设置 adapter.max_output_tokens（若适配器有该属性），"
    "不能沿用新适配器的其他值；旧 Run 没有配置事件时默认 2000；status 返回 max_output_tokens。"
    "如果配置事件存在但损坏，必须报错，不能悄悄当作旧 Run 使用默认值。"
    "保留当前 DeepSeekAdapter 默认值和显式构造参数；保留当前上下文、流量限制、模型失败审计与 file_edit 恢复机制。"
    "只能修改批准的三个源码文件，禁止修改任何测试、存储 Schema 或扩大权限。"
    "先运行测试、阅读所需源码，再用 file_edit 对唯一匹配片段做小修改；file_edit 的 before/after 是局部文本，"
    "零处或多处匹配会被拒绝，请提供足够上下文。不要用 file_patch 重写整个大文件。"
    "本轮会在上下文重建后强制退出，并切断一次真实响应流。恢复后依据已完成操作和测试证据继续。"
    "上下文预算为100000字符。models.py已有所需构造参数，通常无需修改；不要读取context.py、storage.py或test_harness.py等无关大文件。"
    "先读runtime.py并用file_edit完成start、执行配置与status的最小改动，再读cli.py并补参数转发。"
    "不要一次读完所有文件才动手。分别完成一个文件后运行测试，保留目标与授权。"
)

if __name__ == "__main__":
    action = sys.argv[1]
    if action == "prepare":
        live.prepare()
    elif action == "worker":
        raise SystemExit(live.worker(sys.argv[2]))
    elif action == "summarize":
        live.summarize()
    else:
        raise SystemExit(live.supervise(action))
