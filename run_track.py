#!/usr/bin/env python3
"""Zero-dependency remote experiment run tracker (100% Python 3.8+ stdlib).

Usage on server (recommended alias: rt='python3 <dir>/run_track.py'):
    rt python train.py --lr 1e-4
    rt -t smoke python eval.py
    rt -p cs336 -t formal -- bash run_s1.sh

Deploy to a remote server from Mac:
    python3 run_track.py --deploy <ssh_host> <remote_board_dir>
"""
from __future__ import annotations

import fcntl
import json
import os
import re
import shlex
import signal
import socket
import subprocess
import sys
import time
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple


def _find_upwards(start_dir: str, target_name: str) -> Optional[str]:
    cur = os.path.abspath(start_dir)
    while True:
        candidate = os.path.join(cur, target_name)
        if os.path.exists(candidate):
            return candidate
        parent = os.path.dirname(cur)
        if parent == cur:
            return None
        cur = parent


def detect_project_id(explicit: Optional[str], cwd: str) -> str:
    """4-level project detection: -p -> .board_project -> git root -> cwd name."""
    if explicit:
        return explicit.strip()

    env_proj = os.environ.get("BOARD_PROJECT", "").strip()
    if env_proj:
        return env_proj

    marker = _find_upwards(cwd, ".board_project")
    if marker and os.path.isfile(marker):
        try:
            with open(marker, "r", encoding="utf-8") as fh:
                first = fh.readline().strip()
                if first:
                    return first
        except Exception:
            pass

    git_marker = _find_upwards(cwd, ".git")
    if git_marker:
        repo_root = os.path.dirname(git_marker)
        name = os.path.basename(repo_root)
        if name:
            return name

    return os.path.basename(os.path.abspath(cwd)) or "default"


def _get_git_info(cwd: str) -> Tuple[Optional[str], Optional[bool]]:
    try:
        commit_proc = subprocess.run(
            ["git", "rev-parse", "--short", "HEAD"],
            cwd=cwd,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            timeout=2,
        )
        if commit_proc.returncode != 0:
            return None, None
        commit = commit_proc.stdout.strip()
        dirty_proc = subprocess.run(
            ["git", "status", "--porcelain"],
            cwd=cwd,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            timeout=2,
        )
        dirty = bool(dirty_proc.stdout.strip()) if dirty_proc.returncode == 0 else None
        return commit, dirty
    except Exception:
        return None, None


def _get_tmux_session() -> Optional[str]:
    if not os.environ.get("TMUX"):
        return None
    try:
        proc = subprocess.run(
            ["tmux", "display-message", "-p", "#S"],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            timeout=2,
        )
        if proc.returncode == 0:
            return proc.stdout.strip() or None
    except Exception:
        pass
    return None


def _append_jsonl_locked(path: str, record: Dict[str, Any]) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    lock_path = path + ".lock"
    lfh = open(lock_path, "a+", encoding="utf-8")
    try:
        fcntl.flock(lfh.fileno(), fcntl.LOCK_EX)
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(record, ensure_ascii=False) + "\n")
    finally:
        try:
            fcntl.flock(lfh.fileno(), fcntl.LOCK_UN)
        finally:
            lfh.close()


_ANSI_RE = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")


def _extract_clean_error_tail(log_path: str, max_lines: int = 15) -> List[str]:
    """Read tail of log while stripping \\r tqdm progress bar noise."""
    if not os.path.isfile(log_path):
        return []
    try:
        with open(log_path, "rb") as fh:
            fh.seek(0, os.SEEK_END)
            size = fh.tell()
            fh.seek(max(0, size - 65536))
            raw = fh.read().decode("utf-8", errors="replace")
    except Exception:
        return []

    cleaned: List[str] = []
    for raw_line in raw.splitlines():
        if "\r" in raw_line:
            parts = [p for p in raw_line.split("\r") if p.strip()]
            line = parts[-1] if parts else ""
        else:
            line = raw_line
        line = _ANSI_RE.sub("", line).strip()
        if not line:
            continue
        # Skip pure progress-bar lines like " 42%|████      | 42/100 [00:10<00:14]"
        if "%|" in line and ("it/s" in line or "s/it" in line):
            continue
        cleaned.append(line)
    return cleaned[-max_lines:]


def _format_duration(seconds: float) -> str:
    sec = int(max(0, round(seconds)))
    mins, s = divmod(sec, 60)
    hrs, m = divmod(mins, 60)
    if hrs > 0:
        return "{}h {}m {}s".format(hrs, m, s)
    if m > 0:
        return "{}m {}s".format(m, s)
    return "{}s".format(s)


def _deploy_to_server(ssh_host: str, remote_dir: str) -> int:
    src = os.path.abspath(__file__)
    if remote_dir.startswith("~/"):
        mkdir_target = '"$HOME/' + remote_dir[2:].replace('"', '\\"') + '"'
    else:
        mkdir_target = shlex.quote(remote_dir)
    mk = subprocess.run(
        ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=5", ssh_host, "mkdir -p {}".format(mkdir_target)],
        text=True,
    )
    if mk.returncode != 0:
        print("ERROR: failed to create remote dir on {}".format(ssh_host), file=sys.stderr)
        return mk.returncode
    dst = "{}:{}/run_track.py".format(ssh_host, remote_dir.rstrip("/"))
    cp = subprocess.run(["scp", "-o", "BatchMode=yes", src, dst], text=True)
    if cp.returncode == 0:
        print("OK deployed run_track.py -> {}".format(dst))
        print("Tip: you can run on server via: python3 {}/run_track.py <command>".format(remote_dir.rstrip("/")))
    return cp.returncode


def _parse_leading_args(argv: List[str]) -> Tuple[Dict[str, Any], List[str]]:
    """Parse run_track flags before the first command token (or --)."""
    opts: Dict[str, Any] = {
        "project": None,
        "run_type": "formal",
        "base_dir": None,
        "log_path": None,
        "config_path": None,
        "metrics_path": None,
        "name": None,
        "dry_run": False,
        "deploy": None,
    }
    i = 0
    n = len(argv)
    while i < n:
        tok = argv[i]
        if tok == "--":
            return opts, argv[i + 1 :]
        if tok in ("-h", "--help"):
            print(__doc__)
            sys.exit(0)
        if tok == "--deploy" and i + 2 < n:
            opts["deploy"] = (argv[i + 1], argv[i + 2])
            return opts, []
        if tok in ("-p", "--project") and i + 1 < n:
            opts["project"] = argv[i + 1]
            i += 2
            continue
        if tok in ("-t", "--type") and i + 1 < n:
            opts["run_type"] = argv[i + 1]
            i += 2
            continue
        if tok == "--base-dir" and i + 1 < n:
            opts["base_dir"] = argv[i + 1]
            i += 2
            continue
        if tok == "--log" and i + 1 < n:
            opts["log_path"] = argv[i + 1]
            i += 2
            continue
        if tok == "--config" and i + 1 < n:
            opts["config_path"] = argv[i + 1]
            i += 2
            continue
        if tok == "--metrics" and i + 1 < n:
            opts["metrics_path"] = argv[i + 1]
            i += 2
            continue
        if tok == "--name" and i + 1 < n:
            opts["name"] = argv[i + 1]
            i += 2
            continue
        if tok == "--dry-run":
            opts["dry_run"] = True
            i += 1
            continue
        # First non-option token starts the wrapped command
        return opts, argv[i:]
    return opts, []


def main() -> int:
    opts, cmd = _parse_leading_args(sys.argv[1:])

    if opts["deploy"]:
        host, rdir = opts["deploy"]
        return _deploy_to_server(host, rdir)

    cwd = os.getcwd()
    project_id = detect_project_id(opts["project"], cwd)
    base_dir = (
        os.path.expanduser(opts["base_dir"])
        if opts["base_dir"]
        else os.environ.get("RESEARCH_BOARD_DIR")
        or os.path.dirname(os.path.abspath(__file__))
    )

    if opts["dry_run"]:
        print(
            json.dumps(
                {
                    "project_id": project_id,
                    "run_type": opts["run_type"],
                    "base_dir": base_dir,
                    "runs_jsonl": os.path.join(base_dir, project_id, "runs.jsonl"),
                    "command": cmd,
                },
                ensure_ascii=False,
                indent=2,
            )
        )
        return 0

    if not cmd:
        print("ERROR: missing command to run. Example: rt python train.py", file=sys.stderr)
        return 2

    env = os.environ.copy()
    env.setdefault("PYTHONUNBUFFERED", "1")
    # Support leading KEY=VAL env assignments after `rt`, e.g. `rt CUDA_VISIBLE_DEVICES=1 python train.py`
    env_pat = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")
    while cmd and env_pat.match(cmd[0]):
        k, v = cmd.pop(0).split("=", 1)
        env[k] = v
    if not cmd:
        print("ERROR: missing command after env assignments. Example: rt CUDA_VISIBLE_DEVICES=0 python train.py", file=sys.stderr)
        return 2

    ts_slug = datetime.now().strftime("%Y%m%d_%H%M%S")
    tag = opts["name"] or opts["run_type"]
    safe_tag = re.sub(r"[^A-Za-z0-9_-]+", "_", tag)[:24]
    run_id = "{}_{}".format(ts_slug, safe_tag)

    proj_dir = os.path.join(base_dir, project_id)
    runs_path = os.path.join(proj_dir, "runs.jsonl")
    log_path = (
        os.path.abspath(os.path.expanduser(opts["log_path"]))
        if opts["log_path"]
        else os.path.join(proj_dir, "logs", "{}.log".format(run_id))
    )
    os.makedirs(os.path.dirname(log_path), exist_ok=True)

    git_commit, git_dirty = _get_git_info(cwd)
    tmux_session = _get_tmux_session()
    started_at = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    t0 = time.time()

    cancelled = {"flag": False}
    child_holder: Dict[str, Optional[subprocess.Popen]] = {"proc": None}

    def _handle_sig(signum: int, _frame: Any) -> None:
        cancelled["flag"] = True
        proc_ref = child_holder.get("proc")
        if proc_ref and proc_ref.poll() is None:
            try:
                proc_ref.send_signal(signum)
            except Exception:
                pass

    signal.signal(signal.SIGINT, _handle_sig)
    signal.signal(signal.SIGTERM, _handle_sig)

    proc = subprocess.Popen(
        cmd,
        cwd=cwd,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
    )
    child_holder["proc"] = proc

    start_record: Dict[str, Any] = {
        "run_id": run_id,
        "project_id": project_id,
        "run_type": opts["run_type"],
        "status": "running",
        "started_at": started_at,
        "host": socket.gethostname(),
        "gpus": env.get("CUDA_VISIBLE_DEVICES", ""),
        "pid": proc.pid,
        "tmux_session": tmux_session,
        "cwd": cwd,
        "command": " ".join(shlex.quote(c) for c in cmd),
        "git_commit": git_commit,
        "git_dirty": git_dirty,
        "log_path": log_path,
        "config_path": opts["config_path"],
        "metrics_path": opts["metrics_path"],
    }
    _append_jsonl_locked(runs_path, start_record)

    # Stream output live to terminal + log file (use os.read so small lines flush immediately, never blocking for 4KB)
    try:
        with open(log_path, "wb") as log_fh:
            assert proc.stdout is not None
            stdout_fd = proc.stdout.fileno()
            while True:
                chunk = os.read(stdout_fd, 4096)
                if not chunk:
                    break
                sys.stdout.buffer.write(chunk)
                sys.stdout.buffer.flush()
                log_fh.write(chunk)
                log_fh.flush()
    finally:
        exit_code = proc.wait()

    elapsed = time.time() - t0
    finished_at = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    if cancelled["flag"]:
        status = "cancelled"
    elif exit_code == 0:
        status = "done"
    else:
        status = "failed"

    end_record: Dict[str, Any] = {
        "run_id": run_id,
        "project_id": project_id,
        "status": status,
        "exit_code": exit_code,
        "finished_at": finished_at,
        "duration_sec": round(elapsed, 1),
        "duration": _format_duration(elapsed),
        "error_tail": _extract_clean_error_tail(log_path, 15) if status == "failed" else [],
    }
    if opts["metrics_path"] and os.path.isfile(os.path.expanduser(opts["metrics_path"])):
        try:
            with open(os.path.expanduser(opts["metrics_path"]), "r", encoding="utf-8") as mfh:
                end_record["metrics"] = json.load(mfh)
        except Exception:
            pass

    _append_jsonl_locked(runs_path, end_record)
    return exit_code


if __name__ == "__main__":
    sys.exit(main())
