"""Build a local macOS preview from the pinned Electron and CPython distributions."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import platform
import plistlib
import shutil
import subprocess
import sys
import tarfile
from tempfile import TemporaryDirectory
from urllib.parse import quote
from urllib.request import urlopen

from package_windows import copy_file


ROOT = Path(__file__).resolve().parents[1]
DESKTOP = ROOT / 'apps' / 'desktop'
PYTHON_VERSION = '3.11.18'
PYTHON_RELEASE = '20261110'
ARCHITECTURES = {
    'arm64': ('aarch64', '73f1ed14486aa278d331e95f7d6d452f5cfb69d90b418e26e62fd4846d53557d'),
    'x86_64': ('x86_64', '9ff3ea8df9037e692939a3f2348f5fd760239ab8eb9d0d2d11d099457dda63a0'),
}


def sha256(path):
    with path.open('rb') as source:
        return hashlib.file_digest(source, 'sha256').hexdigest()


def python_asset(machine):
    architecture, checksum = ARCHITECTURES[machine]
    name = f'cpython-{PYTHON_VERSION}+{PYTHON_RELEASE}-{architecture}-apple-darwin-install_only.tar.gz'
    url = f'https://github.com/astral-sh/python-build-standalone/releases/download/{PYTHON_RELEASE}/{quote(name)}'
    return name, url, checksum


def install_python(architecture, runtime, staging, supplied):
    if not hasattr(tarfile, 'data_filter'):
        raise RuntimeError('需要带安全解包支持的 Python，请更新当前 Python 的补丁版本')
    name, url, expected = python_asset(architecture)
    archive = supplied if supplied else staging / name
    if not supplied:
        print('正在获取本机架构的 Python 运行时…', flush=True)
        with urlopen(url, timeout=60) as response, archive.open('xb') as target:
            shutil.copyfileobj(response, target)
    if sha256(archive) != expected:
        raise RuntimeError('Python 运行时与上游发布的 SHA-256 不一致')
    unpack = staging / 'python-extracted'
    unpack.mkdir()
    with tarfile.open(archive, 'r:gz') as source:
        source.extractall(unpack, filter='data')
    (unpack / 'python').rename(runtime)
    executable = runtime / 'bin' / 'python3'
    subprocess.run(['/usr/bin/lipo', '-verify_arch', architecture, str(executable)], check=True)
    site = runtime / 'lib' / 'python3.11' / 'site-packages'
    site.mkdir(exist_ok=True)
    backend_path = os.path.relpath(runtime.parent / 'backend', site)
    (site / 'agent-studio.pth').write_text(backend_path + '\n', encoding='utf-8')
    return {'version': PYTHON_VERSION, 'asset': name, 'archive_sha256': expected}


def copy_application(resources, package):
    app = resources / 'app'
    for directory, extensions in (('dist-main', {'.cjs'}), ('dist-renderer', {'.html','.js','.css','.svg','.png','.woff2'})):
        base = DESKTOP / directory
        for source in sorted(base.rglob('*')):
            if source.is_file() and not source.name.startswith('._'):
                if source.suffix not in extensions:
                    raise RuntimeError('未知桌面构建文件 ' + source.name)
                copy_file(source, app / directory / source.relative_to(base))
    (app / 'package.json').write_text(json.dumps({key:package[key] for key in ('name','version','main')}, indent=2) + '\n', encoding='utf-8')
    backend = resources / 'backend' / 'agent_platform'
    for source in sorted((ROOT / 'agent_platform').iterdir()):
        if not source.name.startswith('._') and (source.suffix == '.py' or source.name == 'request-schema.json'):
            copy_file(source, backend / source.name)


def inventory(bundle):
    result = {}
    for directory, children, files in os.walk(bundle, followlinks=False):
        for name in sorted(children + files):
            item = Path(directory) / name
            key = item.relative_to(bundle).as_posix()
            if item.is_symlink():
                if not item.resolve(strict=True).is_relative_to(bundle.resolve()):
                    raise RuntimeError('应用内链接指向了包外 ' + key)
                result[key] = {'link': os.readlink(item)}
            elif item.is_file():
                result[key] = {'sha256': sha256(item)}
    return result


def check_python(resources, cwd):
    executable = resources / 'python' / 'bin' / 'python3'
    code = '''import ssl,sqlite3,sys
from pathlib import Path
import agent_platform.bridge as bridge
resources=Path(sys.executable).resolve().parents[2]
assert sys.flags.isolated and resources.name=='Resources'
assert all(Path(path).resolve().is_relative_to(resources) for path in sys.path)
assert Path(bridge.__file__).resolve().is_relative_to(resources/'backend')
print(sys.version.split()[0])
'''
    result = subprocess.run([str(executable), '-I', '-B', '-c', code], cwd=cwd, capture_output=True, text=True, check=True, timeout=30)
    if result.stdout.strip() != PYTHON_VERSION:
        raise RuntimeError('包内 Python 版本不符')


def configure_bundle(bundle, version):
    contents = bundle / 'Contents'
    info = contents / 'Info.plist'
    with info.open('rb') as stream:
        values = plistlib.load(stream)
    if values.get('CFBundleExecutable') != 'Electron':
        raise RuntimeError('Electron 入口名称与锁定版本不符')
    # Electron checks the executable basename for app.isPackaged in its Main process.
    (contents / 'MacOS' / 'Electron').rename(contents / 'MacOS' / 'AgentStudio')
    values.update(CFBundleExecutable='AgentStudio', CFBundleName='Agent Studio', CFBundleDisplayName='Agent Studio',
                  CFBundleIdentifier='local.agentstudio.preview', CFBundleShortVersionString=version)
    with info.open('wb') as stream:
        plistlib.dump(values, stream)


def build(output, supplied=None):
    architecture = platform.machine()
    if sys.platform != 'darwin' or architecture not in ARCHITECTURES:
        raise RuntimeError('此预览包需要在 Apple Silicon 或 Intel Mac 上构建')
    if output.is_symlink():
        raise RuntimeError('请选择普通目录中的 .app 输出路径')
    output = output.resolve()
    manifest = output.with_suffix('.mac-build.json')
    if (output.suffix != '.app' or output.exists() or manifest.exists() or manifest.is_symlink() or
            output == ROOT or ROOT.is_relative_to(output)):
        raise RuntimeError('请选择一个尚不存在的 .app 输出路径')
    package = json.loads((DESKTOP / 'package.json').read_text(encoding='utf-8'))
    electron_dir = DESKTOP / 'node_modules' / 'electron' / 'dist'
    electron = electron_dir / 'Electron.app'
    if (electron_dir / 'version').read_text().strip() != package['devDependencies']['electron']:
        raise RuntimeError('本机 Electron 与锁定版本不一致')
    subprocess.run(['/usr/bin/lipo','-verify_arch',architecture,str(electron/'Contents/MacOS/Electron')],check=True)
    subprocess.run(['npm','run','build'],cwd=DESKTOP,check=True)
    output.parent.mkdir(parents=True,exist_ok=True)
    with TemporaryDirectory(prefix='.agentstudio-building-', dir=output.parent) as folder:
        staging = Path(folder)
        staged = staging / output.name
        shutil.copytree(electron,staged,symlinks=True)
        resources = staged / 'Contents' / 'Resources'
        (resources / 'default_app.asar').unlink(missing_ok=True)
        copy_application(resources,package)
        for name in ('LICENSE', 'LICENSES.chromium.html'):
            if (electron_dir / name).is_file():
                copy_file(electron_dir / name, resources / 'third-party' / name)
        runtime = install_python(architecture,resources/'python',staging,supplied)
        check_python(resources,staging)
        configure_bundle(staged, package['version'])
        # Prebuilt Electron's nested frameworks and helpers retain their existing signatures.
        subprocess.run(['/usr/bin/codesign','--force','--sign','-','--timestamp=none',str(staged)],check=True)
        subprocess.run(['/usr/bin/codesign','--verify','--deep','--strict',str(staged)],check=True)
        files = inventory(staged)
        if output.exists() or output.is_symlink():
            raise RuntimeError('应用输出目录已被占用')
        staged.rename(output)
    result = {'format':1,'platform':'darwin','architecture':architecture,'app':str(output),'app_version':package['version'],
              'electron':package['devDependencies']['electron'],'python':runtime,'local_ad_hoc_signature':True,
              'distribution_signed':False,'external_dependencies':['Git on PATH'],'files':files}
    with manifest.open('x',encoding='utf-8') as stream:
        json.dump(result,stream,ensure_ascii=False,indent=2)
    return {'app':str(output),'manifest':str(manifest),'architecture':architecture,'files':len(files)}


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--out',type=Path,required=True)
    parser.add_argument('--python-archive',type=Path,help='本机已有的、符合固定校验值的 Python 压缩包')
    args = parser.parse_args()
    try:
        print(json.dumps(build(args.out,args.python_archive),ensure_ascii=False),flush=True)
    except (OSError,RuntimeError,subprocess.SubprocessError,tarfile.TarError) as error:
        parser.exit(2, f'macOS 本地构建未完成：{error}\n')
