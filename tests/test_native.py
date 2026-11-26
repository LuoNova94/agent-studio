import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

from agent_platform.native import test_process
from agent_platform.workspace import run_tests


class NativeProcessTest(unittest.TestCase):
    def test_argv_unicode_exit_code_and_environment(self):
        with tempfile.TemporaryDirectory(prefix="agent space ") as directory:
            code = "import os,sys; print(sys.argv[1]); print(os.getenv('DEEPSEEK_API_KEY', 'absent')); sys.exit(7)"
            result = run_tests(Path(directory), [sys.executable, "-c", code, "中文 参数\"quoted"], timeout=5)
            self.assertEqual(result["exit_code"], 7)
            self.assertIn("中文 参数\"quoted", result["output"])
            self.assertIn("absent", result["output"])

    def test_descendants_stopped_after_exit_and_timeout(self):
        for parent_waits in (False, True):
            with self.subTest(parent_waits=parent_waits), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                child = ("import pathlib,time; pathlib.Path('ready').write_text('ready'); "
                         "time.sleep(1); pathlib.Path('escaped').write_text('bad')")
                parent = ("import pathlib,subprocess,sys,time; "
                          f"subprocess.Popen([sys.executable, '-c', {child!r}]); "
                          "\nwhile not pathlib.Path('ready').exists(): time.sleep(0.01)\n" +
                          ("time.sleep(20)" if parent_waits else ""))
                result = run_tests(root, [sys.executable, "-c", parent], timeout=0.6 if parent_waits else 5)
                self.assertTrue((root / "ready").exists())
                self.assertEqual(result["timed_out"], parent_waits)
                time.sleep(1.1)
                self.assertFalse((root / "escaped").exists())

    @unittest.skipUnless(os.name == "nt", "Windows Job Object lifecycle")
    def test_return_waits_for_descendant_to_release_working_directory(self):
        import ctypes
        from ctypes import wintypes

        kernel = ctypes.WinDLL('kernel32', use_last_error=True)
        kernel.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
        kernel.OpenProcess.restype = wintypes.HANDLE
        kernel.WaitForSingleObject.argtypes = (wintypes.HANDLE, wintypes.DWORD)
        kernel.WaitForSingleObject.restype = wintypes.DWORD
        kernel.CloseHandle.argtypes = (wintypes.HANDLE,)
        kernel.CloseHandle.restype = wintypes.BOOL
        with tempfile.TemporaryDirectory() as directory:
            cwd = Path(directory) / 'job-workspace'
            cwd.mkdir()
            marker = Path(directory) / 'descendant.pid'
            child = ('import os, pathlib, sys, time; '
                     'pathlib.Path(sys.argv[1]).write_text(str(os.getpid())); time.sleep(30)')
            parent = ('import pathlib, subprocess, sys, time\n'
                      f'subprocess.Popen([sys.executable, "-I", "-c", {child!r}, sys.argv[1]])\n'
                      'while not pathlib.Path(sys.argv[1]).is_file(): time.sleep(0.01)\n')
            process_handle = None
            try:
                with test_process([sys.executable, '-I', '-c', parent, str(marker)], cwd=cwd) as launcher:
                    self.assertEqual(launcher.wait(timeout=10), 0)
                    process_handle = kernel.OpenProcess(0x00100000, False, int(marker.read_text()))  # SYNCHRONIZE
                    self.assertTrue(process_handle)
                    self.assertEqual(kernel.WaitForSingleObject(process_handle, 0), 258)  # WAIT_TIMEOUT
                self.assertEqual(kernel.WaitForSingleObject(process_handle, 0), 0)  # WAIT_OBJECT_0
                cwd.rmdir()
            finally:
                if process_handle:
                    kernel.WaitForSingleObject(process_handle, 3000)
                    kernel.CloseHandle(process_handle)

    @unittest.skipUnless(os.name == "nt", "Windows Job Object lifecycle")
    def test_owner_crash_stops_test_descendants(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            child = ("import pathlib,time; pathlib.Path('ready').write_text('ready'); "
                     "time.sleep(1); pathlib.Path('escaped').write_text('bad')")
            owner = ("from pathlib import Path; from agent_platform.workspace import run_tests; "
                     f"run_tests(Path({directory!r}), [{sys.executable!r}, '-c', {child!r}], timeout=20)")
            with subprocess.Popen([sys.executable, "-B", "-c", owner]) as process:
                try:
                    deadline = time.monotonic() + 5
                    while not (root / "ready").exists() and process.poll() is None and time.monotonic() < deadline:
                        time.sleep(0.01)
                    self.assertTrue((root / "ready").exists())
                finally:
                    process.kill()
                    process.wait()
            time.sleep(1.1)
            self.assertFalse((root / "escaped").exists())
