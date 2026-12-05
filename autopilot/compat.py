"""The few operating-system calls that differ between macOS and Windows. Everything else is portable as written."""
import os
import subprocess
import sys
import time

IS_WINDOWS = sys.platform == "win32"
# Repo-relative interpreter of the autopilot venv, in the form the `claude -p` Bash tool (Git Bash on Windows) runs.
VENV_PYTHON = "autopilot/.venv/Scripts/python" if IS_WINDOWS else "autopilot/.venv/bin/python"
# Windows locks a byte range, and a locked range cannot be read by anyone else. Lock one byte far past the pid the
# file holds, so the pid stays readable for diagnostics.
_WIN_LOCK_OFFSET = 1 << 30

if IS_WINDOWS:
    import msvcrt
else:
    import fcntl


def try_lock(fd: int) -> bool:
    """Take an exclusive lock on fd without waiting. False while another process holds it. The OS drops the lock
    when the fd is closed or the holder dies."""
    try:
        if IS_WINDOWS:
            pos = os.lseek(fd, 0, os.SEEK_CUR)
            os.lseek(fd, _WIN_LOCK_OFFSET, os.SEEK_SET)
            try:
                msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
            finally:
                os.lseek(fd, pos, os.SEEK_SET)
        else:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except (BlockingIOError, PermissionError):
        return False
    except OSError as e:
        if IS_WINDOWS and e.errno in (13, 36):    # EACCES / EDEADLK: region locked by another process
            return False
        raise
    return True


def open_lock_file(path) -> int:
    """os.open for a lock file that never follows a symlink. Windows has no O_NOFOLLOW, so a symlink is refused
    before opening; only the candidate's own account can plant one, so the gap between check and open is accepted."""
    if IS_WINDOWS:
        if os.path.islink(path):
            raise OSError(f"refusing to open a symlinked lock file: {path}")
        return os.open(path, os.O_CREAT | os.O_RDWR, 0o644)
    return os.open(path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o644)


def lock(fd: int, poll_s: float = 0.2) -> None:
    """Take an exclusive lock on fd, waiting as long as it takes."""
    if not IS_WINDOWS:
        fcntl.flock(fd, fcntl.LOCK_EX)
        return
    while not try_lock(fd):                       # msvcrt's blocking mode gives up after 10 s
        time.sleep(poll_s)


def fsync_dir(path) -> None:
    """Persist a directory entry change. Windows cannot open a directory as a file and commits entries itself."""
    if IS_WINDOWS:
        return
    fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def new_group_kwargs() -> dict:
    """Popen arguments that put the child in its own process group, so kill_tree can reach its descendants."""
    if IS_WINDOWS:
        return {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP}
    return {"start_new_session": True}


def kill_tree(pid: int) -> None:
    """Kill pid and every process it started. A process that is already gone is not an error."""
    if IS_WINDOWS:
        subprocess.run(["taskkill", "/F", "/T", "/PID", str(pid)], stdin=subprocess.DEVNULL,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)
        return
    import signal
    try:
        os.killpg(pid, signal.SIGKILL)
    except ProcessLookupError:
        pass


def with_path(env: dict, *dirs) -> dict:
    """env with dirs prepended to PATH, using this platform's separator."""
    return {**env, "PATH": os.pathsep.join([*(str(d) for d in dirs), env.get("PATH", "")])}
