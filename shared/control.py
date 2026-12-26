"""Universal cooperative stop/cancellation control for Agentic Job OS.

Supports:
- Terminal hotkeys (Windows TTY): Ctrl+C (graceful; 2nd press force-quits), Ctrl+S, 'q'.
- OS signals: SIGINT, SIGTERM, and Windows SIGBREAK.
- External terminal command IPC: `python main.py stop [--force] [--list]` via runtime files.
- Thread-safe cancel hooks so in-flight HTTP/LLM clients can be aborted immediately.

Strict architecture rule: `shared/` never imports from `layers/`.
"""

from __future__ import annotations

import json
import os
import signal
import sys
import threading
import time
import uuid
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterator, Optional

_ACTIVE_LOCK = threading.RLock()
_ACTIVE_CONTROLLER: Optional["RunController"] = None

_STILL_ACTIVE = 259
_PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
_PROCESS_TERMINATE = 0x0001
_ERROR_ACCESS_DENIED = 5


class RunCancelledError(Exception):
    """Raised when a running pipeline step is stopped by the user."""


class RunAlreadyActiveError(RuntimeError):
    """Raised when a single-run lock is already held by another live process."""


# --------------------------------------------------------------------------- Active registry helpers


def get_active_controller() -> Optional["RunController"]:
    with _ACTIVE_LOCK:
        return _ACTIVE_CONTROLLER


def get_stop_event() -> Optional[threading.Event]:
    ctrl = get_active_controller()
    return ctrl.stop_event if ctrl is not None else None


def is_stop_requested(stop_event: Optional[threading.Event] = None) -> bool:
    if stop_event is not None and stop_event.is_set():
        return True
    ctrl = get_active_controller()
    return bool(ctrl is not None and ctrl.stop_event.is_set())


def is_force_stop_requested() -> bool:
    ctrl = get_active_controller()
    return bool(ctrl is not None and ctrl.force_event.is_set())


def check_stop(context: str = "", stop_event: Optional[threading.Event] = None) -> None:
    if not is_stop_requested(stop_event):
        return
    ctrl = get_active_controller()
    reason = ctrl.stop_reason if (ctrl is not None and ctrl.stop_reason) else "Stopped by user"
    if context:
        raise RunCancelledError(f"{reason} (at {context})")
    raise RunCancelledError(reason)


def interruptible_sleep(
    seconds: float,
    stop_event: Optional[threading.Event] = None,
) -> bool:
    """Sleep up to `seconds`, waking immediately on stop. Returns True if stopped."""
    delay = max(0.0, float(seconds))
    ev = stop_event if stop_event is not None else get_stop_event()
    if ev is None:
        if delay > 0.0:
            time.sleep(delay)
        return False
    if ev.is_set():
        return True
    if delay <= 0.0:
        return False
    return bool(ev.wait(delay))


def register_cancel_hook(fn: Callable[[], None]) -> Callable[[], None]:
    """Register a callback invoked when stop is requested on the active controller.

    Returns an unregister callable (safe no-op if no active controller exists).
    """
    ctrl = get_active_controller()
    if ctrl is None:
        return lambda: None
    return ctrl.add_cancel_hook(fn)


# --------------------------------------------------------------------------- Runtime dir & PID helpers


def get_runtime_dir(runtime_dir: Optional[str | Path] = None) -> Path:
    if runtime_dir is not None and str(runtime_dir).strip():
        return Path(runtime_dir)
    env_dir = os.environ.get("JOBOS_RUNTIME_DIR", "").strip()
    if env_dir:
        return Path(env_dir)
    return Path(__file__).resolve().parent.parent / "data" / "runtime"


def _runs_dir(runtime_dir: Optional[str | Path] = None) -> Path:
    return get_runtime_dir(runtime_dir) / "runs"


def _atomic_write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(f"{path.suffix}.{os.getpid()}.{uuid.uuid4().hex[:6]}.tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, path)


@contextmanager
def single_run_lock(
    name: str,
    *,
    runtime_dir: Optional[str | Path] = None,
    command: str = "",
) -> Iterator[Path]:
    """Acquire an atomic PID-verified lock file under `data/runtime/<name>.lock`."""
    safe_name = "".join(ch if (ch.isalnum() or ch in ("-", "_")) else "_" for ch in (name or "run")).strip("_") or "run"
    lock_dir = get_runtime_dir(runtime_dir)
    lock_dir.mkdir(parents=True, exist_ok=True)
    lock_path = lock_dir / f"{safe_name}.lock"
    my_pid = os.getpid()
    run_id = f"{my_pid}_{uuid.uuid4().hex[:8]}"
    payload = {
        "name": safe_name,
        "pid": my_pid,
        "run_id": run_id,
        "command": command or safe_name,
        "started_at": datetime.now(timezone.utc).replace(microsecond=0).isoformat(),
    }

    def _try_create() -> bool:
        try:
            fd = os.open(str(lock_path), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:
            return False
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(payload, fh, ensure_ascii=False, indent=2)
        except Exception:
            lock_path.unlink(missing_ok=True)
            raise
        return True

    if not _try_create():
        existing: dict[str, Any] = {}
        try:
            raw = json.loads(lock_path.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                existing = raw
        except Exception:
            existing = {}
        try:
            holder_pid = int(existing.get("pid") or 0)
        except (TypeError, ValueError):
            holder_pid = 0
        started_at = str(existing.get("started_at") or "unknown")
        if holder_pid > 0 and holder_pid != my_pid and is_pid_alive(holder_pid):
            raise RunAlreadyActiveError(
                f"Another '{safe_name}' run is already active (PID {holder_pid}, started {started_at})."
            )
        if holder_pid == my_pid:
            raise RunAlreadyActiveError(
                f"Another '{safe_name}' run is already active in this process (PID {holder_pid})."
            )
        # Stale lock from dead/crashed process: clean up and retry once.
        lock_path.unlink(missing_ok=True)
        if not _try_create():
            raise RunAlreadyActiveError(
                f"Another '{safe_name}' run acquired lock '{lock_path.name}' concurrently."
            )

    try:
        yield lock_path
    finally:
        try:
            current = json.loads(lock_path.read_text(encoding="utf-8"))
            if isinstance(current, dict) and current.get("run_id") == run_id and int(current.get("pid") or 0) == my_pid:
                lock_path.unlink(missing_ok=True)
        except FileNotFoundError:
            pass
        except Exception:
            pass


def is_pid_alive(pid: int) -> bool:
    if not isinstance(pid, int) or pid <= 0:
        return False
    if os.name == "nt":
        try:
            import ctypes
            from ctypes import wintypes

            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            handle = kernel32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
            if not handle:
                return ctypes.get_last_error() == _ERROR_ACCESS_DENIED
            try:
                exit_code = wintypes.DWORD()
                ok = kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code))
                if not ok:
                    return False
                return int(exit_code.value) == _STILL_ACTIVE
            finally:
                kernel32.CloseHandle(handle)
        except Exception:
            return False
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False


def terminate_pid(pid: int) -> bool:
    """Force-terminate another process by PID (never terminates self)."""
    if not isinstance(pid, int) or pid <= 0 or pid == os.getpid():
        return False
    if os.name == "nt":
        try:
            import ctypes

            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            handle = kernel32.OpenProcess(_PROCESS_TERMINATE, False, int(pid))
            if not handle:
                return False
            try:
                return bool(kernel32.TerminateProcess(handle, 130))
            finally:
                kernel32.CloseHandle(handle)
        except Exception:
            return False
    try:
        os.kill(pid, signal.SIGTERM)
        return True
    except OSError:
        return False


# --------------------------------------------------------------------------- Keyboard hotkeys


def is_windows_tty() -> bool:
    return os.name == "nt" and sys.stdin is not None and sys.stdin.isatty()


def poll_stop_keypress() -> Optional[str]:
    """Non-blocking Windows TTY check for stop keys: Ctrl+S ('\\x13'), 'q', 'Q'."""
    if not is_windows_tty():
        return None
    try:
        import msvcrt

        while msvcrt.kbhit():
            ch = msvcrt.getwch()
            if ch in ("\x00", "\xe0"):
                # Extended key (arrow/function key): consume the second scan code.
                if msvcrt.kbhit():
                    msvcrt.getwch()
                continue
            if ch == "\x13":
                return "Ctrl+S"
            if ch in ("q", "Q"):
                return "key 'q'"
    except Exception:
        return None
    return None


# --------------------------------------------------------------------------- External stop IPC


@dataclass
class ActiveRunInfo:
    run_id: str
    pid: int
    command: str
    argv: list[str]
    started_at: str
    started_epoch: float
    run_file: Path
    stop_file: Path


def _read_stop_payload(path: Path) -> tuple[str, bool]:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(raw, dict):
            reason = str(raw.get("reason") or "terminal command (python main.py stop)")
            force = bool(raw.get("force", False))
            return reason, force
    except Exception:
        pass
    return "terminal command (python main.py stop)", False


def list_active_runs(
    runtime_dir: Optional[str | Path] = None,
    *,
    prune_stale: bool = True,
) -> list[ActiveRunInfo]:
    rdir = _runs_dir(runtime_dir)
    if not rdir.exists():
        return []
    active: list[ActiveRunInfo] = []
    for run_file in sorted(rdir.glob("run_*.json")):
        try:
            data = json.loads(run_file.read_text(encoding="utf-8"))
        except Exception:
            if prune_stale:
                run_file.unlink(missing_ok=True)
            continue
        if not isinstance(data, dict):
            if prune_stale:
                run_file.unlink(missing_ok=True)
            continue
        run_id = str(data.get("run_id") or run_file.stem.replace("run_", "", 1))
        try:
            pid = int(data.get("pid") or 0)
        except (TypeError, ValueError):
            pid = 0
        stop_file = rdir / f"stop_{run_id}.flag"
        if not is_pid_alive(pid):
            if prune_stale:
                run_file.unlink(missing_ok=True)
                stop_file.unlink(missing_ok=True)
            continue
        active.append(
            ActiveRunInfo(
                run_id=run_id,
                pid=pid,
                command=str(data.get("command") or "main.py"),
                argv=[str(a) for a in (data.get("argv") or [])],
                started_at=str(data.get("started_at") or ""),
                started_epoch=float(data.get("started_epoch") or 0.0),
                run_file=run_file,
                stop_file=stop_file,
            )
        )
    active.sort(key=lambda r: r.started_epoch)
    return active


def send_stop_command(
    *,
    runtime_dir: Optional[str | Path] = None,
    force: bool = False,
    wait_sec: float = 5.0,
    reason: str = "terminal command (python main.py stop)",
) -> dict[str, list[dict[str, Any]]]:
    """Signal all live Agentic Job OS runs to stop via per-run flag files."""
    rt = get_runtime_dir(runtime_dir)
    global_stop = rt / "STOP"
    my_pid = os.getpid()
    runs = [r for r in list_active_runs(rt, prune_stale=True) if r.pid != my_pid]
    result: dict[str, list[dict[str, Any]]] = {
        "signaled": [],
        "stopped": [],
        "still_running": [],
        "terminated": [],
    }
    if not runs:
        if global_stop.exists():
            global_stop.unlink(missing_ok=True)
        return result

    payload = {"reason": reason, "force": bool(force), "ts": time.time()}
    for run in runs:
        _atomic_write_json(run.stop_file, payload)
        result["signaled"].append(
            {"run_id": run.run_id, "pid": run.pid, "command": run.command}
        )

    eff_wait = max(0.0, float(wait_sec))
    grace_wait = min(1.5, eff_wait) if force else eff_wait
    deadline = time.monotonic() + grace_wait
    remaining = list(runs)
    while remaining and time.monotonic() < deadline:
        still: list[ActiveRunInfo] = []
        for run in remaining:
            if not is_pid_alive(run.pid) or not run.run_file.exists():
                result["stopped"].append(
                    {"run_id": run.run_id, "pid": run.pid, "command": run.command}
                )
            else:
                still.append(run)
        remaining = still
        if remaining:
            time.sleep(min(0.15, max(0.01, deadline - time.monotonic())))

    if remaining and force:
        for run in list(remaining):
            if is_pid_alive(run.pid):
                if terminate_pid(run.pid):
                    result["terminated"].append(
                        {"run_id": run.run_id, "pid": run.pid, "command": run.command}
                    )
                    run.run_file.unlink(missing_ok=True)
                    run.stop_file.unlink(missing_ok=True)
                    remaining.remove(run)
            else:
                result["stopped"].append(
                    {"run_id": run.run_id, "pid": run.pid, "command": run.command}
                )
                remaining.remove(run)

    for run in remaining:
        if not is_pid_alive(run.pid) or not run.run_file.exists():
            result["stopped"].append(
                {"run_id": run.run_id, "pid": run.pid, "command": run.command}
            )
        else:
            result["still_running"].append(
                {"run_id": run.run_id, "pid": run.pid, "command": run.command}
            )
    return result


# --------------------------------------------------------------------------- RunController


class RunController:
    """Coordinates OS signals, Windows hotkeys, file-based stop IPC, and cancel hooks."""

    def __init__(
        self,
        command: str,
        argv: Optional[list[str]] = None,
        *,
        runtime_dir: Optional[str | Path] = None,
        enable_signals: bool = True,
        enable_keyboard: Optional[bool] = None,
        enable_file_watch: Optional[bool] = None,
        show_hint: bool = False,
    ) -> None:
        self.command = command
        self.argv = list(argv or [])
        self.run_id = f"{os.getpid()}_{uuid.uuid4().hex[:8]}"
        self.started_epoch = time.time()
        self.started_at = datetime.now(timezone.utc).replace(microsecond=0).isoformat()
        self.runtime_dir = get_runtime_dir(runtime_dir)
        self.run_file = self.runtime_dir / "runs" / f"run_{self.run_id}.json"
        self.stop_file = self.runtime_dir / "runs" / f"stop_{self.run_id}.flag"
        self.global_stop_file = self.runtime_dir / "STOP"

        in_pytest = bool(os.environ.get("PYTEST_CURRENT_TEST"))
        explicit_rt = runtime_dir is not None or bool(os.environ.get("JOBOS_RUNTIME_DIR", "").strip())
        if enable_keyboard is None:
            self.enable_keyboard = (False if in_pytest else is_windows_tty())
        else:
            self.enable_keyboard = bool(enable_keyboard)
        if enable_file_watch is None:
            self.enable_file_watch = bool(explicit_rt or not in_pytest)
        else:
            self.enable_file_watch = bool(enable_file_watch)
        self.enable_signals = bool(enable_signals)
        self.show_hint = bool(show_hint)

        self.stop_event = threading.Event()
        self.force_event = threading.Event()
        self._closed_event = threading.Event()
        self._lock = threading.RLock()
        self._cancel_hooks: dict[int, Callable[[], None]] = {}
        self._next_hook_id = 0
        self.stop_reason: str = ""
        self._prev_handlers: dict[int, Any] = {}
        self._prev_controller: Optional[RunController] = None
        self._watcher_thread: Optional[threading.Thread] = None
        self._on_main_thread = False
        self._file_registered = False

    def add_cancel_hook(self, fn: Callable[[], None]) -> Callable[[], None]:
        with self._lock:
            hook_id = self._next_hook_id
            self._next_hook_id += 1
            self._cancel_hooks[hook_id] = fn
            already_stopped = self.stop_event.is_set()
        if already_stopped:
            try:
                fn()
            except Exception:
                pass

        def _unregister() -> None:
            with self._lock:
                self._cancel_hooks.pop(hook_id, None)

        return _unregister

    def _run_cancel_hooks(self) -> None:
        with self._lock:
            hooks = list(self._cancel_hooks.values())
        for fn in hooks:
            try:
                fn()
            except Exception:
                pass

    def request_stop(self, trigger: str, *, force: bool = False) -> None:
        emit_msg = ""
        with self._lock:
            first_stop = not self.stop_event.is_set()
            first_force = force and not self.force_event.is_set()
            if first_stop:
                self.stop_reason = trigger
                self.stop_event.set()
                if not force:
                    emit_msg = (
                        f"\n[!] Stop requested ({trigger}) — stopping cleanly and saving progress... "
                        "(Press Ctrl+C again or run 'python main.py stop --force' to force quit.)"
                    )
            if force:
                self.stop_event.set()
                self.force_event.set()
                if first_force:
                    self.stop_reason = trigger
                    emit_msg = "\n[!] Force quit requested — aborting immediately."
        if emit_msg:
            try:
                print(emit_msg, flush=True)
            except Exception:
                pass
        if first_stop or first_force:
            self._run_cancel_hooks()

    def _install_signal_handlers(self) -> None:
        self._on_main_thread = threading.current_thread() is threading.main_thread()
        if not (self._on_main_thread and self.enable_signals):
            return

        sig_labels = {
            getattr(signal, "SIGINT", None): "Ctrl+C",
            getattr(signal, "SIGTERM", None): "SIGTERM",
            getattr(signal, "SIGBREAK", None): "Ctrl+Break",
        }

        def _handle(signum: int, frame: Any) -> None:
            label = sig_labels.get(signum) or f"signal {signum}"
            if not self.stop_event.is_set():
                self.request_stop(label)
                return
            self.request_stop(f"{label} (force)", force=True)
            raise KeyboardInterrupt()

        for sig_name in ("SIGINT", "SIGTERM", "SIGBREAK"):
            sig = getattr(signal, sig_name, None)
            if sig is None:
                continue
            try:
                self._prev_handlers[sig] = signal.getsignal(sig)
                signal.signal(sig, _handle)
            except (ValueError, OSError):
                pass

    def _restore_signal_handlers(self) -> None:
        if not self._on_main_thread:
            return
        for sig, prev in self._prev_handlers.items():
            try:
                signal.signal(sig, prev)
            except (ValueError, OSError):
                pass
        self._prev_handlers.clear()

    def _watch_loop(self) -> None:
        while not self._closed_event.is_set():
            if self.enable_keyboard and not self.stop_event.is_set():
                key = poll_stop_keypress()
                if key:
                    self.request_stop(key)

            if self.enable_file_watch:
                if self.stop_file.exists():
                    reason, force = _read_stop_payload(self.stop_file)
                    if not self.stop_event.is_set() or (force and not self.force_event.is_set()):
                        self.request_stop(reason, force=force)
                elif self.global_stop_file.exists():
                    try:
                        mtime = self.global_stop_file.stat().st_mtime
                    except OSError:
                        mtime = 0.0
                    if mtime >= (self.started_epoch - 0.5):
                        reason, force = _read_stop_payload(self.global_stop_file)
                        if not self.stop_event.is_set() or (force and not self.force_event.is_set()):
                            self.request_stop(reason, force=force)

            self._closed_event.wait(0.12)

    def __enter__(self) -> "RunController":
        global _ACTIVE_CONTROLLER
        with _ACTIVE_LOCK:
            self._prev_controller = _ACTIVE_CONTROLLER
            _ACTIVE_CONTROLLER = self

        self._install_signal_handlers()

        if self.enable_file_watch:
            try:
                list_active_runs(self.runtime_dir, prune_stale=True)
                _atomic_write_json(
                    self.run_file,
                    {
                        "run_id": self.run_id,
                        "pid": os.getpid(),
                        "command": self.command,
                        "argv": self.argv,
                        "started_at": self.started_at,
                        "started_epoch": self.started_epoch,
                    },
                )
                self._file_registered = True
            except OSError:
                self._file_registered = False

        if self.enable_keyboard or self.enable_file_watch:
            self._watcher_thread = threading.Thread(
                target=self._watch_loop,
                name="run-control-watcher",
                daemon=True,
            )
            self._watcher_thread.start()

        if self.show_hint:
            if self.enable_keyboard:
                print(
                    "[control] Stop anytime: press Ctrl+C, Ctrl+S, 'q', "
                    "or run 'python main.py stop' in another terminal.",
                    flush=True,
                )
            else:
                print(
                    "[control] Stop anytime: press Ctrl+C, "
                    "or run 'python main.py stop' in another terminal.",
                    flush=True,
                )
        return self

    def __exit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> bool:
        global _ACTIVE_CONTROLLER
        self._closed_event.set()
        if self._watcher_thread is not None:
            self._watcher_thread.join(timeout=0.5)
            self._watcher_thread = None

        if self._file_registered:
            self.run_file.unlink(missing_ok=True)
            self.stop_file.unlink(missing_ok=True)
            self._file_registered = False

        self._restore_signal_handlers()
        with _ACTIVE_LOCK:
            if _ACTIVE_CONTROLLER is self:
                _ACTIVE_CONTROLLER = self._prev_controller
        return False

    @classmethod
    @contextmanager
    def activate(
        cls,
        command: str,
        argv: Optional[list[str]] = None,
        *,
        runtime_dir: Optional[str | Path] = None,
        enable_signals: bool = True,
        enable_keyboard: Optional[bool] = None,
        enable_file_watch: Optional[bool] = None,
        show_hint: bool = False,
    ) -> Iterator["RunController"]:
        ctrl = cls(
            command=command,
            argv=argv,
            runtime_dir=runtime_dir,
            enable_signals=enable_signals,
            enable_keyboard=enable_keyboard,
            enable_file_watch=enable_file_watch,
            show_hint=show_hint,
        )
        with ctrl:
            yield ctrl
