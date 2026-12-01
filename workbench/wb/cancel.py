"""中途停止任务:选错文件、选错用途时不用等它跑完。

做法:
  1. 每个任务在自己的线程里跑(见 worker.py),线程开始时 bind(任务号)。
  2. 这个线程(以及它开的复核线程)启动的外部命令(whisper、yt-dlp、ffmpeg、Claude / Codex / Harness 命令行)都登记在任务名下;
     request(任务号) 把它们连同子进程一起结束。
  3. 停止后,这个任务的线程再写数据库(更新进度、写日志)就抛 Cancelled,一路退出;它不是 Exception 的子类,
     流程里 `except Exception` / `except LLMError` 之类不会把它吞掉。
     调 DeepSeek 接口这类网络请求没法打断,等这一次请求回来、下一次写进度时就停。
"""
import os
import signal
import subprocess
import threading
import weakref


class Cancelled(BaseException):
    """任务被手动停止"""


_lock = threading.Lock()
_flags = set()
_procs = {}            # 任务号 → WeakSet(Popen)
_local = threading.local()
_Popen = subprocess.Popen


def bind(tid):
    """当前线程替任务 tid 干活(任务线程、复核线程开始时调)"""
    _local.tid = tid


def unbind():
    _local.tid = None


def current():
    return getattr(_local, "tid", None)


def requested(tid):
    return tid in _flags


def check_write(tid):
    """任务线程要写数据库前调:这个任务已经停了就抛 Cancelled(别的线程,比如网页接口,照常写)"""
    if tid in _flags and current() == tid:
        raise Cancelled()


def check():
    tid = current()
    if tid is not None and tid in _flags:
        raise Cancelled()


def _kill(p):
    if p.poll() is not None:
        return
    try:
        if os.name == "nt":       # 连子进程一起结束(whisper 是 lsk 开的子进程)
            _Popen(["taskkill", "/F", "/T", "/PID", str(p.pid)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).wait(15)
        else:
            os.killpg(p.pid, signal.SIGKILL)
    except (OSError, subprocess.SubprocessError):
        pass
    try:
        p.kill()
    except OSError:
        pass


def request(tid):
    """停止任务 tid:打上标记,结束它正在跑的外部命令"""
    with _lock:
        _flags.add(tid)
        procs = list(_procs.get(tid, ()))
    for p in procs:
        _kill(p)


def clear(tid):
    """任务线程退出后清掉标记(之后点重跑能正常跑)"""
    with _lock:
        _flags.discard(tid)
        _procs.pop(tid, None)


class TrackedPopen(_Popen):
    """任务线程里开的外部命令登记到任务名下;非 Windows 上放进单独的进程组,停止时整组结束"""

    def __init__(self, *args, **kw):
        tid = current()
        if tid is not None and os.name != "nt" and "start_new_session" not in kw and "preexec_fn" not in kw:
            kw["start_new_session"] = True
        super().__init__(*args, **kw)
        if tid is None:
            return
        with _lock:
            _procs.setdefault(tid, weakref.WeakSet()).add(self)
            stopped = tid in _flags
        if stopped:
            _kill(self)


def install():
    """把 subprocess.Popen 换成会登记的版本(subprocess.run 也走它)"""
    subprocess.Popen = TrackedPopen
