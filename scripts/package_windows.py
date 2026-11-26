"""Build a local Windows portable preview from the installed, pinned Electron.

No downloads or user state are included. The selected Python 3.11 installation
supplies its executable, standard library, extension DLLs and license.
"""

import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import struct
import subprocess
import sys
import uuid
import zipfile


ROOT = Path(__file__).resolve().parents[1]
DESKTOP = ROOT / "apps" / "desktop"


def copy_file(source, target):
    if source.is_symlink() or not source.is_file():
        raise RuntimeError(f"Missing or linked build input: {source.name}")
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(source, target)


def require_x64(executable):
    with executable.open("rb") as stream:
        stream.seek(0x3C)
        offset = struct.unpack("<I", stream.read(4))[0]
        stream.seek(offset)
        if stream.read(6) != b"PE\x00\x00\x64\x86":
            raise RuntimeError("An x64 Windows executable is required: " + executable.name)


def build(output, archive_requested=False):
    if sys.platform != "win32" or struct.calcsize("P") != 8 or sys.version_info[:2] != (3, 11):
        raise RuntimeError("Windows x64 and Python 3.11 are required for this preview builder")
    if output.exists():
        raise RuntimeError("Output already exists; choose a new directory to retain prior builds")
    archive_path = output.with_name(output.name + ".zip")
    if archive_requested and archive_path.exists():
        raise RuntimeError("Archive already exists; choose a new output name")
    if output == ROOT or ROOT.is_relative_to(output):
        raise RuntimeError("Output must not contain the source workspace")
    package = json.loads((DESKTOP / "package.json").read_text(encoding="utf-8"))
    electron = DESKTOP / "node_modules" / "electron" / "dist"
    electron_version = (electron / "version").read_text().strip()
    if electron_version != package["devDependencies"]["electron"]:
        raise RuntimeError("Installed Electron does not match the pinned version")
    require_x64(electron / "electron.exe")
    require_x64(Path(sys.base_prefix) / "python.exe")
    subprocess.run(["npm.cmd", "run", "build"], cwd=DESKTOP, check=True)
    output.parent.mkdir(parents=True, exist_ok=True)
    stage = output.with_name(output.name + ".staging-" + uuid.uuid4().hex[:8])
    stage.mkdir()
    # The Electron distribution contains its licenses and Chromium notices.
    for source in sorted(electron.rglob("*")):
        if source.is_file():
            if source.relative_to(electron).parts[0] == "resources":
                continue  # replace the default demo with our allowlisted app
            copy_file(source, stage / source.relative_to(electron))
    (stage / "electron.exe").rename(stage / "AgentStudio.exe")
    resources = stage / "resources"
    app = resources / "app"
    for directory, extensions in (("dist-main", {".cjs"}), ("dist-renderer", {".html", ".js", ".css", ".svg", ".png", ".woff2"})):
        for source in sorted((DESKTOP / directory).rglob("*")):
            if source.is_file() and not source.name.startswith("._"):
                if source.suffix not in extensions:
                    raise RuntimeError("Unexpected application build asset: " + source.name)
                copy_file(source, app / directory / source.relative_to(DESKTOP / directory))
    (app / "package.json").write_text(json.dumps({"name": package["name"], "version": package["version"], "main": package["main"]}, indent=2) + "\n", encoding="utf-8")
    backend = resources / "backend" / "agent_platform"
    for source in sorted((ROOT / "agent_platform").iterdir()):
        if not source.name.startswith("._") and (source.suffix == ".py" or source.name == "request-schema.json"):
            copy_file(source, backend / source.name)
    python_home = Path(sys.base_prefix)
    runtime = resources / "python"
    for name in ("python.exe", "python3.dll", "python311.dll", "vcruntime140.dll", "vcruntime140_1.dll", "LICENSE.txt"):
        copy_file(python_home / name, runtime / name)
    for source in sorted((python_home / "DLLs").iterdir()):
        if source.suffix in {".dll", ".pyd"} and not source.stem.startswith(("_test", "tcl", "tk", "_tkinter")):
            copy_file(source, runtime / "DLLs" / source.name)
    excluded = {"site-packages", "__pycache__", "test", "tests", "idlelib", "tkinter", "turtledemo", "ensurepip", "venv"}
    library = python_home / "Lib"
    with zipfile.ZipFile(runtime / "python311.zip", "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for directory, children, files in os.walk(library):
            children[:] = sorted(name for name in children if name not in excluded)
            for name in sorted(files):
                source = Path(directory) / name
                if source.suffix == ".py" and not name.startswith("._"):
                    if source.is_symlink():
                        raise RuntimeError("Linked Python library input")
                    # Fixed archive timestamps make library output stable for the same inputs.
                    info = zipfile.ZipInfo(source.relative_to(library).as_posix(), (2020, 1, 1, 0, 0, 0))
                    info.compress_type = zipfile.ZIP_DEFLATED
                    archive.writestr(info, source.read_bytes())
    # Preserve ordinary Python working-directory imports for approved project
    # tests. App workers separately use -I and only this bundled site path.
    copy_file(library / "os.py", runtime / "Lib" / "os.py")
    site = runtime / "Lib" / "site-packages"
    site.mkdir()
    (site / "agent-studio.pth").write_text("../../../backend\n", encoding="utf-8")
    (stage / "使用说明.txt").write_text(
        "Agent Studio Windows x64 便携预览版\n\n"
        "完整解压后运行 AgentStudio.exe；不要单独复制 exe。\n"
        "已包含 Python 与应用后端；电脑仍需安装 Git 并加入 PATH。\n"
        "请仅打开可信 Git 仓库；任务测试在当前系统账户下执行。\n"
        "状态与加密凭据保存在本机用户目录，移动程序不会带走密钥。\n"
        "本预览包未签名，无自动更新；macOS 尚未实际构建验收。\n"
        "组件版本及文件校验见 build-manifest.json；这不是外部正式发行版。\n", encoding="utf-8")
    files = {source.relative_to(stage).as_posix(): hashlib.sha256(source.read_bytes()).hexdigest()
             for source in sorted(stage.rglob("*")) if source.is_file()}
    manifest = {"format": 1, "platform": "win32-x64", "app_version": package["version"],
                "electron_version": electron_version, "python_version": sys.version.split()[0],
                "signed": False, "external_dependencies": ["Git on PATH"], "files": files}
    (stage / "build-manifest.json").write_text(json.dumps(manifest, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    # Smoke the bundled interpreter in isolation, from outside the source tree.
    code = "import sys,sqlite3,ssl,ctypes; from pathlib import Path; import agent_platform.bridge; assert sys.flags.isolated; assert all(Path(p).resolve().is_relative_to(Path(sys.executable).parents[1]) for p in sys.path); print(sys.version.split()[0])"
    smoke = subprocess.run([str(runtime / "python.exe"), "-I", "-B", "-c", code], cwd=stage, check=True, capture_output=True, text=True)
    if smoke.stdout.strip() != manifest["python_version"]:
        raise RuntimeError("Bundled interpreter version mismatch")
    stage.rename(output)
    if archive_requested:
        with zipfile.ZipFile(archive_path, "x", compression=zipfile.ZIP_DEFLATED) as archive:
            for source in sorted(output.rglob("*")):
                if source.is_file():
                    archive.write(source, Path(output.name) / source.relative_to(output))
    print(json.dumps({"ok": True, "output": str(output), "files": len(files), "python": manifest["python_version"], "electron": electron_version,
                      "archive": str(archive_path) if archive_requested else None,
                      "archive_sha256": hashlib.sha256(archive_path.read_bytes()).hexdigest() if archive_requested else None}))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, default=ROOT / "dist" / "AgentStudio-win32-x64")
    parser.add_argument("--archive", action="store_true", help="Also create a ZIP beside the portable directory")
    args = parser.parse_args()
    build(args.out.resolve(), args.archive)
