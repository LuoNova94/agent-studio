"""Native task locks and ownership of test process trees."""

import contextlib
import errno
import json
import os
import signal
import stat
import subprocess
import sys
import threading
import time


_owned_processes = {}
_ownership_lock = threading.Lock()


def _register_stop(callback):
    token = object()
    with _ownership_lock:
        _owned_processes[token] = callback
    return token


def _unregister_stop(token):
    with _ownership_lock:
        _owned_processes.pop(token, None)


def terminate_owned_processes():
    """Worker watchdog: stop owned tool groups before a forced parent-loss exit."""
    with _ownership_lock:
        callbacks = list(_owned_processes.values())
    for callback in callbacks:
        try:
            callback()
        except OSError:
            pass


def is_link(path):
    try:
        info = path.lstat()
    except FileNotFoundError:
        return False
    return stat.S_ISLNK(info.st_mode) or bool(getattr(info, "st_file_attributes", 0) & 0x400)


def lock_file(stream):
    if os.name == "nt":
        import msvcrt
        stream.seek(0)
        try:
            msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError as exc:
            if exc.errno in {errno.EACCES, errno.EAGAIN, errno.EDEADLK}:
                raise BlockingIOError from exc
            raise
    else:
        import fcntl
        fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)


def unlock_file(stream):
    if os.name == "nt":
        import msvcrt
        stream.seek(0)
        msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)
    else:
        import fcntl
        fcntl.flock(stream, fcntl.LOCK_UN)


@contextlib.contextmanager
def test_process(argv, **options):
    if os.name != "nt":
        launcher = ("import json,os,sys; sys.stdin.buffer.read(1) == b'1' or sys.exit(1); "
                    "argv=json.loads(sys.argv[1]); os.execvpe(argv[0],argv,os.environ)")
        with subprocess.Popen([sys.executable, "-I", "-B", "-c", launcher, json.dumps(argv)],
                              stdin=subprocess.PIPE, start_new_session=True, **options) as proc:
            def stop():
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                proc.wait()
            token = _register_stop(stop)
            try:
                proc.stdin.write(b"1")
                proc.stdin.close()
                yield proc
            finally:
                stop()
                _unregister_stop(token)
        return

    # Gate the approved command until its launcher belongs to our Job Object.
    # Descendants inherit membership; closing the job also handles parent crashes.
    launcher = ("import json,subprocess,sys; "
                "sys.stdin.buffer.read(1) == b'1' or sys.exit(1); "
                "sys.exit(subprocess.call(json.loads(sys.argv[1]), stdin=subprocess.DEVNULL))")
    with WindowsJob() as job:
        with subprocess.Popen([sys.executable, "-I", "-B", "-c", launcher, json.dumps(argv)],
                              stdin=subprocess.PIPE, creationflags=subprocess.CREATE_NO_WINDOW,
                              **options) as proc:
            token = None
            try:
                job.assign(proc.pid)
                token = _register_stop(job.stop)
                proc.stdin.write(b"1")
                proc.stdin.close()
                yield proc
            finally:
                try:
                    if token is not None:
                        job.stop()
                finally:
                    if token is not None:
                        _unregister_stop(token)
                    # The launcher may still be outside the job if assignment failed.
                    if proc.stdin and not proc.stdin.closed:
                        proc.stdin.close()
                    if proc.poll() is None:
                        proc.kill()
                    proc.wait()


class WindowsJob:
    def __init__(self):
        import ctypes
        from ctypes import wintypes
        self._close_lock = threading.Lock()

        class BasicLimits(ctypes.Structure):
            _fields_ = [("ProcessTime", ctypes.c_int64), ("JobTime", ctypes.c_int64),
                        ("Flags", wintypes.DWORD), ("MinWorkingSet", ctypes.c_size_t),
                        ("MaxWorkingSet", ctypes.c_size_t), ("ActiveProcesses", wintypes.DWORD),
                        ("Affinity", ctypes.c_size_t), ("Priority", wintypes.DWORD),
                        ("Scheduling", wintypes.DWORD)]

        class ExtendedLimits(ctypes.Structure):
            _fields_ = [("Basic", BasicLimits), ("IoCounters", ctypes.c_uint64 * 6),
                        ("ProcessMemory", ctypes.c_size_t), ("JobMemory", ctypes.c_size_t),
                        ("PeakProcessMemory", ctypes.c_size_t), ("PeakJobMemory", ctypes.c_size_t)]

        self.api = ctypes.WinDLL("kernel32", use_last_error=True)
        for name, arguments, result in (
            ("CreateJobObjectW", [ctypes.c_void_p, wintypes.LPCWSTR], wintypes.HANDLE),
            ("SetInformationJobObject", [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD], wintypes.BOOL),
            ("OpenProcess", [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD], wintypes.HANDLE),
            ("AssignProcessToJobObject", [wintypes.HANDLE, wintypes.HANDLE], wintypes.BOOL),
            ("QueryInformationJobObject", [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p,
                                           wintypes.DWORD, wintypes.LPDWORD], wintypes.BOOL),
            ("IsProcessInJob", [wintypes.HANDLE, wintypes.HANDLE, wintypes.LPBOOL], wintypes.BOOL),
            ("TerminateJobObject", [wintypes.HANDLE, wintypes.UINT], wintypes.BOOL),
            ("WaitForSingleObject", [wintypes.HANDLE, wintypes.DWORD], wintypes.DWORD),
            ("CloseHandle", [wintypes.HANDLE], wintypes.BOOL),
        ):
            function = getattr(self.api, name)
            function.argtypes, function.restype = arguments, result
        self.handle = self.api.CreateJobObjectW(None, None)
        if not self.handle:
            raise ctypes.WinError(ctypes.get_last_error())
        limits = ExtendedLimits()
        limits.Basic.Flags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        if not self.api.SetInformationJobObject(self.handle, 9, ctypes.byref(limits), ctypes.sizeof(limits)):
            error = ctypes.WinError(ctypes.get_last_error())
            self.close()
            raise error

    def assign(self, pid):
        import ctypes
        process = self.api.OpenProcess(0x0101, False, pid)  # SET_QUOTA | TERMINATE
        if not process:
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            if not self.api.AssignProcessToJobObject(self.handle, process):
                raise ctypes.WinError(ctypes.get_last_error())
        finally:
            self.api.CloseHandle(process)

    def _process_ids(self, deadline):
        import ctypes
        from ctypes import wintypes

        capacity = 16
        while True:
            class ProcessIds(ctypes.Structure):
                _fields_ = [("Assigned", wintypes.DWORD), ("Count", wintypes.DWORD),
                            ("Ids", ctypes.c_size_t * capacity)]

            members = ProcessIds()
            if self.api.QueryInformationJobObject(self.handle, 3, ctypes.byref(members),
                                                  ctypes.sizeof(members), None):
                if members.Count == members.Assigned:
                    return members.Ids[:members.Count]
            else:
                error = ctypes.get_last_error()
                if error != 234:  # ERROR_MORE_DATA
                    raise ctypes.WinError(error)
            if time.monotonic() >= deadline:
                raise TimeoutError("Could not enumerate Windows job processes before cleanup deadline")
            capacity = max(capacity * 2, members.Assigned)

    def _stop_processes(self):
        import ctypes
        from ctypes import wintypes

        deadline = time.monotonic() + 3
        terminated = False
        while True:
            with contextlib.ExitStack() as handles:
                running = []
                for pid in self._process_ids(deadline):
                    # SYNCHRONIZE | PROCESS_QUERY_LIMITED_INFORMATION
                    process = self.api.OpenProcess(0x101000, False, pid)
                    if not process:
                        error = ctypes.get_last_error()
                        if error == 87:  # ERROR_INVALID_PARAMETER: PID exited since enumeration.
                            continue
                        raise ctypes.WinError(error)
                    handles.callback(self.api.CloseHandle, process)
                    member = wintypes.BOOL()
                    if not self.api.IsProcessInJob(process, self.handle, ctypes.byref(member)):
                        raise ctypes.WinError(ctypes.get_last_error())
                    if not member.value:  # PID was reused outside the job.
                        continue
                    status = self.api.WaitForSingleObject(process, 0)
                    if status == 258:  # WAIT_TIMEOUT
                        running.append(process)
                    elif status != 0:  # WAIT_OBJECT_0
                        raise ctypes.WinError(ctypes.get_last_error())
                if terminated and not running:
                    return
                if not self.api.TerminateJobObject(self.handle, 1):
                    raise ctypes.WinError(ctypes.get_last_error())
                terminated = True
                for process in running:
                    remaining_ms = max(0, int((deadline - time.monotonic()) * 1000))
                    status = self.api.WaitForSingleObject(process, remaining_ms)
                    if status == 258:  # WAIT_TIMEOUT
                        raise TimeoutError("Windows job processes did not exit before cleanup deadline")
                    if status != 0:  # WAIT_OBJECT_0
                        raise ctypes.WinError(ctypes.get_last_error())
                # A member can start a descendant between the snapshot and termination.
                if time.monotonic() >= deadline:
                    raise TimeoutError("Windows job processes did not exit before cleanup deadline")

    def stop(self):
        with self._close_lock:
            if self.handle:
                try:
                    self._stop_processes()
                finally:
                    self.api.CloseHandle(self.handle)
                    self.handle = None

    def close(self):
        with self._close_lock:
            handle = self.handle
            self.handle = None
        if handle:
            self.api.CloseHandle(handle)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()
