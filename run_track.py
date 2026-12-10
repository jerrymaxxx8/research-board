#!/usr/bin/env python3
"""Zero-dependency remote experiment run tracker (100% Python 3.8+ stdlib).

Usage on server (recommended alias: rr='python3 <dir>/run_track.py'):
    rr --name s1_kl02 python train.py --kl 0.2
    rr -p sdft-paper --name dev40_smoke -t smoke -- python eval.py
    rr -p my-proj --name fsdp2_sft -- bash run_s1.sh

Deploy to a remote server from Mac:
    python3 run_track.py --deploy-server <server_id> [--remote-dir <remote_board_dir>]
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
    """Format elapsed seconds strictly as compact dhm (e.g. '1d2h15m', '1h27m', '11m', '0m')."""
    total_mins = int(max(0.0, float(seconds)) // 60)
    days, rem = divmod(total_mins, 1440)
    hrs, mins = divmod(rem, 60)
    parts: List[str] = []
    if days > 0:
        parts.append("{}d".format(days))
    if hrs > 0:
        parts.append("{}h".format(hrs))
    if mins > 0 or not parts:
        parts.append("{}m".format(mins))
    return "".join(parts)


def _build_deploy_cmds(
    server_cfg: Dict[str, Any], remote_dir: Optional[str] = None
) -> Tuple[List[str], List[str], str, str]:
    """Build (ssh_mkdir_cmd, scp_cmd, target_label, remote_dir) supporting alias, port, key, and jump host."""
    src = os.path.abspath(__file__)
    rdir = (remote_dir or server_cfg.get("remote_board_dir") or "~/.research_board").strip().rstrip("/") or "~/.research_board"
    if rdir == "~":
        mkdir_target = '"$HOME"'
    elif rdir.startswith("~/"):
        mkdir_target = '"$HOME"/' + shlex.quote(rdir[2:])
    else:
        mkdir_target = shlex.quote(rdir)

    ssh_host = str(server_cfg.get("ssh_host") or "").strip()
    ssh_cfg = server_cfg.get("ssh") if isinstance(server_cfg.get("ssh"), dict) else {}
    ssh_opts = ["-o", "BatchMode=yes", "-o", "ConnectTimeout=5"]
    scp_opts = ["-o", "BatchMode=yes", "-o", "ConnectTimeout=5"]

    if ssh_host:
        if ssh_host.startswith("-"):
            raise ValueError("ssh_host cannot start with '-'")
        target = ssh_host
    else:
        host = str(ssh_cfg.get("host") or "").strip()
        if not host or host.startswith("-"):
            raise ValueError("server missing valid ssh_host or ssh.host")
        user = str(ssh_cfg.get("user") or "").strip()
        if user.startswith("-"):
            raise ValueError("ssh.user cannot start with '-'")
        port = ssh_cfg.get("port")
        key_path = str(ssh_cfg.get("key_path") or "").strip()
        proxy_jump = str(ssh_cfg.get("proxy_jump") or "").strip()
        if proxy_jump and not proxy_jump.startswith("-"):
            ssh_opts += ["-J", proxy_jump]
            scp_opts += ["-J", proxy_jump]
        if key_path:
            kp = os.path.expanduser(key_path)
            ssh_opts += ["-i", kp]
            scp_opts += ["-i", kp]
        if port is not None and str(port).strip().isdigit():
            pstr = str(int(str(port).strip()))
            ssh_opts += ["-p", pstr]
            scp_opts += ["-P", pstr]
        target = "{}@{}".format(user, host) if user else host

    dst = "{}:{}/run_track.py".format(target, rdir)
    ssh_cmd = ["ssh"] + ssh_opts + ["--", target, "mkdir -p {}".format(mkdir_target)]
    scp_cmd = ["scp"] + scp_opts + ["--", src, dst]
    return ssh_cmd, scp_cmd, target, rdir


def _run_deploy(ssh_cmd: List[str], scp_cmd: List[str], target: str, rdir: str, is_password_auth: bool = False) -> int:
    mk = subprocess.run(ssh_cmd, text=True)
    if mk.returncode != 0:
        print("ERROR: failed to create remote dir on {}".format(target), file=sys.stderr)
        if is_password_auth:
            print("HINT: --deploy-server uses BatchMode=yes (key auth). For password-only servers, copy run_track.py manually or configure SSH key auth first.", file=sys.stderr)
        return mk.returncode
    cp = subprocess.run(scp_cmd, text=True)
    if cp.returncode == 0:
        print("OK deployed run_track.py -> {}:{}/run_track.py".format(target, rdir))
        print("Run on server via: python3 {}/run_track.py -p <pid> --name <exp_name> -- <command>".format(rdir))
    return cp.returncode


def _deploy_to_server(ssh_host: str, remote_dir: str) -> int:
    ssh_cmd, scp_cmd, target, rdir = _build_deploy_cmds({"ssh_host": ssh_host}, remote_dir)
    return _run_deploy(ssh_cmd, scp_cmd, target, rdir)


def _sync_remote_board_dir(cfg_path: str, server_id: str, rdir: str) -> bool:
    """Atomically sync remote_board_dir back to local config/servers.json under .servers.lock."""
    lock_path = os.path.join(os.path.dirname(cfg_path), ".servers.lock")
    os.makedirs(os.path.dirname(lock_path), exist_ok=True)
    with open(lock_path, "a+", encoding="utf-8") as lfh:
        fcntl.flock(lfh.fileno(), fcntl.LOCK_EX)
        try:
            with open(cfg_path, "r", encoding="utf-8") as fh:
                doc = json.load(fh)
            srv = next(
                (s for s in doc.get("servers", []) if isinstance(s, dict) and s.get("id") == server_id),
                None,
            )
            if not srv or srv.get("remote_board_dir") == rdir:
                return False
            srv["remote_board_dir"] = rdir
            tmp = "{}.tmp.{}".format(cfg_path, os.getpid())
            with open(tmp, "w", encoding="utf-8") as out:
                json.dump(doc, out, ensure_ascii=False, indent=2)
                out.write("\n")
            os.replace(tmp, cfg_path)
            return True
        finally:
            fcntl.flock(lfh.fileno(), fcntl.LOCK_UN)


def _deploy_by_server_id(server_id: str, remote_dir: Optional[str] = None) -> int:
    base = os.path.dirname(os.path.abspath(__file__))
    cfg_path = os.path.join(base, "config", "servers.json")
    if not os.path.isfile(cfg_path):
        print("ERROR: config/servers.json not found next to run_track.py", file=sys.stderr)
        return 1
    with open(cfg_path, "r", encoding="utf-8") as fh:
        doc = json.load(fh)
    srv = next((s for s in doc.get("servers", []) if isinstance(s, dict) and s.get("id") == server_id), None)
    if not srv:
        print("ERROR: server_id '{}' not found in config/servers.json".format(server_id), file=sys.stderr)
        return 1
    if srv.get("mock"):
        print("ERROR: server '{}' still has mock=true; switch to real server config first".format(server_id), file=sys.stderr)
        return 1
    try:
        ssh_cmd, scp_cmd, target, rdir = _build_deploy_cmds(srv, remote_dir=remote_dir)
    except ValueError as exc:
        print("ERROR: {}".format(exc), file=sys.stderr)
        return 1
    is_pw = isinstance(srv.get("ssh"), dict) and str(srv["ssh"].get("auth") or "").lower() == "password"
    rc = _run_deploy(ssh_cmd, scp_cmd, target, rdir, is_password_auth=is_pw)
    if rc == 0 and _sync_remote_board_dir(cfg_path, server_id, rdir):
        print("OK synced remote_board_dir='{}' -> config/servers.json ({})".format(rdir, server_id))
    return rc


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
        "deploy_server": None,
        "remote_dir": None,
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
        if tok in ("--deploy-server", "--remote-dir", "-p", "--project", "-t", "--type", "--base-dir", "--log", "--config", "--metrics", "--name"):
            if i + 1 >= n:
                raise SystemExit("ERROR: option '{}' requires a value".format(tok))
            key_map = {
                "--deploy-server": "deploy_server",
                "--remote-dir": "remote_dir",
                "-p": "project",
                "--project": "project",
                "-t": "run_type",
                "--type": "run_type",
                "--base-dir": "base_dir",
                "--log": "log_path",
                "--config": "config_path",
                "--metrics": "metrics_path",
                "--name": "name",
            }
            opts[key_map[tok]] = argv[i + 1]
            i += 2
            continue
        if tok == "--deploy":
            if i + 2 >= n:
                raise SystemExit("ERROR: --deploy requires <ssh_host> <remote_board_dir>")
            opts["deploy"] = (argv[i + 1], argv[i + 2])
            return opts, []
        if tok == "--dry-run":
            opts["dry_run"] = True
            i += 1
            continue
        # First non-option token starts the wrapped command
        return opts, argv[i:]
    return opts, []


def main() -> int:
    opts, cmd = _parse_leading_args(sys.argv[1:])

    if opts["deploy_server"]:
        return _deploy_by_server_id(opts["deploy_server"], remote_dir=opts["remote_dir"])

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
    default_log_path = os.path.join(proj_dir, "logs", "{}.log".format(run_id))
    if not opts["log_path"] and os.path.exists(default_log_path):
        run_id = "{}_{}".format(run_id, os.getpid())
        default_log_path = os.path.join(proj_dir, "logs", "{}.log".format(run_id))
    log_path = (
        os.path.abspath(os.path.expanduser(opts["log_path"]))
        if opts["log_path"]
        else default_log_path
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
                os.killpg(proc_ref.pid, signum)
            except Exception:
                try:
                    proc_ref.send_signal(signum)
                except Exception:
                    pass

    signal.signal(signal.SIGINT, _handle_sig)
    signal.signal(signal.SIGTERM, _handle_sig)
    if hasattr(signal, "SIGHUP"):
        signal.signal(signal.SIGHUP, _handle_sig)

    proc = subprocess.Popen(
        cmd,
        cwd=cwd,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        start_new_session=True,
    )
    child_holder["proc"] = proc

    cmd_str = " ".join(shlex.quote(c) for c in cmd)
    gpus_str = env.get("CUDA_VISIBLE_DEVICES", "")
    start_record: Dict[str, Any] = {
        "run_id": run_id,
        "project_id": project_id,
        "run_type": opts["run_type"],
        "status": "running",
        "started_at": started_at,
        "host": socket.gethostname(),
        "gpus": gpus_str,
        "pid": proc.pid,
        "tmux_session": tmux_session,
        "cwd": cwd,
        "command": cmd_str,
        "git_commit": git_commit,
        "git_dirty": git_dirty,
        "log_path": log_path,
        "config_path": opts["config_path"],
        "metrics_path": opts["metrics_path"],
    }
    _append_jsonl_locked(runs_path, start_record)

    # Stream output live to terminal + log file (use os.read so small lines flush immediately, never blocking for 4KB)
    stdout_broken = False
    try:
        with open(log_path, "wb") as log_fh:
            assert proc.stdout is not None
            stdout_fd = proc.stdout.fileno()
            while True:
                try:
                    chunk = os.read(stdout_fd, 4096)
                except InterruptedError:
                    continue
                if not chunk:
                    break
                if not stdout_broken:
                    try:
                        sys.stdout.buffer.write(chunk)
                        sys.stdout.buffer.flush()
                    except (BrokenPipeError, OSError):
                        stdout_broken = True
                        try:
                            devnull_fd = os.open(os.devnull, os.O_WRONLY)
                            os.dup2(devnull_fd, sys.stdout.fileno())
                            os.close(devnull_fd)
                        except OSError:
                            pass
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
        "run_type": opts["run_type"],
        "status": status,
        "exit_code": exit_code,
        "started_at": started_at,
        "finished_at": finished_at,
        "duration_sec": round(elapsed, 1),
        "duration": _format_duration(elapsed),
        "gpus": gpus_str,
        "tmux_session": tmux_session,
        "command": cmd_str,
        "log_path": log_path,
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
