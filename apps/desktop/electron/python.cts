import { spawnSync } from 'node:child_process'
import { existsSync } from 'node:fs'
import path from 'node:path'

export function privateEnvironment(): NodeJS.ProcessEnv {
  const allowed = new Set(['PATH', 'SYSTEMROOT', 'WINDIR', 'TEMP', 'TMP', 'TMPDIR', 'LANG', 'LC_ALL'])
  const env: NodeJS.ProcessEnv = {}
  for (const [key, value] of Object.entries(process.env)) if (allowed.has(key.toUpperCase())) env[key] = value
  return { ...env, PYTHONUTF8: '1', PYTHONDONTWRITEBYTECODE: '1' }
}
export function pythonArguments(args: string[]): string[] {
  return process.versions.electron && !process.defaultApp ? ['-I', ...args] : args
}
export function pythonExecutable(env: NodeJS.ProcessEnv): string {
  if (process.versions.electron && !process.defaultApp) {
    const bundled = path.join(process.resourcesPath, 'python', process.platform === 'win32' ? 'python.exe' : 'bin/python3')
    if (!existsSync(bundled)) throw Object.assign(new Error('应用内置运行环境缺失，请重新解压完整安装包'), { code: 'PYTHON_NOT_FOUND' })
    return bundled
  }
  if (process.platform !== 'win32') return 'python3'
  const discovered = spawnSync('py', ['-3.11', '-c', 'import sys; print(sys.executable)'], { env, encoding: 'utf8', windowsHide: true, timeout: 10000 })
  if (discovered.status !== 0 || !discovered.stdout.trim()) throw Object.assign(new Error('未找到 Python 3.11，请先安装后重新打开应用'), { code: 'PYTHON_NOT_FOUND' })
  return discovered.stdout.trim()
}
