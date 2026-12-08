#!/usr/bin/env python3
"""Remote GPU / CPU / Disk / tmux / runs.jsonl probe (V2).

- 100% Python 3.8+ standard library, zero background threads or polling.
- Single compound SSH round-trip per server (BatchMode=yes, strict timeouts).
- Strict zero-write disk cache when meaningful state signature is unchanged.
- GPU 4-state semantics: 'mine' (green), 'err' (red), 'others' (yellow), 'idle' (gray).
"""
from __future__ import annotations

import concurrent.futures
import json
import os
import shlex
import subprocess
import threading
import time
from datetime import datetime
from typing import Any, Dict, List, Optional


class RemoteProbeManager:
    """On-demand multi-server SSH prober with per-server cooldown and disk cache."""

    def __init__(self, base_dir: str, settings: Dict[str, Any]) -> None:
        self.base_dir = base_dir
        self.settings = settings
        self.cache_dir = os.path.join(base_dir, settings.get("cache_dir", ".cache"))
        os.makedirs(self.cache_dir, exist_ok=True)
        self._lock = threading.Lock()
        self._mem_cache: Dict[str, Dict[str, Any]] = {}
        self._last_probe_ts: Dict[str, float] = {}
        self._last_flush_sig: Dict[str, str] = {}

    def _cache_path(self, server_id: str) -> str:
        safe = "".join(ch if ch.isalnum() or ch in "-_" else "_" for ch in server_id)
        return os.path.join(self.cache_dir, "remote_{}.json".format(safe))

    def _load_disk_cache(self, server_id: str) -> Optional[Dict[str, Any]]:
        path = self._cache_path(server_id)
        if not os.path.isfile(path):
            return None
        try:
            with open(path, "r", encoding="utf-8") as fh:
                return json.load(fh)
        except Exception:
            return None

    @staticmethod
    def _cache_sig(payload: Dict[str, Any]) -> str:
        """Signature excludes volatile timestamps/CPU ticks so unchanged polls do 0 disk writes."""
        sig_obj = {
            "online": payload.get("online"),
            "disks": [
                (d.get("mount"), d.get("avail_gb"), d.get("level"), d.get("primary"))
                for d in payload.get("disks", [])
            ],
            "gpus": [
                (g.get("index"), g.get("state"), g.get("owner_label"))
                for g in payload.get("gpus", [])
            ],
            "tmux": [s.get("name") for s in payload.get("tmux", [])],
            "runs": {
                pid: [(r.get("run_id"), r.get("status"), r.get("live_status")) for r in runs]
                for pid, runs in payload.get("runs_by_project", {}).items()
            },
        }
        return json.dumps(sig_obj, sort_keys=True, ensure_ascii=False)

    def _maybe_flush_cache(self, server_id: str, payload: Dict[str, Any]) -> None:
        path = self._cache_path(server_id)
        sig = self._cache_sig(payload)
        with self._lock:
            prev_sig = self._last_flush_sig.get(server_id)
            if prev_sig is None and os.path.isfile(path):
                existing = self._load_disk_cache(server_id)
                if existing is not None:
                    prev_sig = self._cache_sig(existing)
                    self._last_flush_sig[server_id] = prev_sig
            if sig == prev_sig and os.path.isfile(path):
                return
            self._last_flush_sig[server_id] = sig

        tmp = "{}.tmp.{}".format(path, os.getpid())
        try:
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump(payload, fh, ensure_ascii=False, indent=2)
            os.replace(tmp, path)
        except Exception:
            try:
                if os.path.exists(tmp):
                    os.remove(tmp)
            except Exception:
                pass

    def probe_servers(
        self,
        servers: List[Dict[str, Any]],
        projects_by_server: Dict[str, List[Dict[str, Any]]],
        force: bool = False,
    ) -> Dict[str, Dict[str, Any]]:
        if not servers:
            return {}
        results: Dict[str, Dict[str, Any]] = {}
        max_workers = min(6, max(1, len(servers)))
        with concurrent.futures.ThreadPoolExecutor(max_workers=max_workers) as pool:
            future_map = {
                pool.submit(
                    self._probe_single,
                    srv,
                    projects_by_server.get(srv["id"], []),
                    force,
                ): srv["id"]
                for srv in servers
            }
            for fut in concurrent.futures.as_completed(future_map):
                sid = future_map[fut]
                try:
                    results[sid] = fut.result()
                except Exception as exc:
                    results[sid] = self._build_offline_result(
                        sid, sid, "探针异常: {}".format(exc)
                    )
        return results

    def _probe_single(
        self,
        server: Dict[str, Any],
        projects: List[Dict[str, Any]],
        force: bool,
    ) -> Dict[str, Any]:
        sid = server["id"]
        cooldown = float(self.settings.get("remote_cooldown_sec", 15))
        now = time.time()

        with self._lock:
            last_ts = self._last_probe_ts.get(sid, 0.0)
            cached_mem = self._mem_cache.get(sid)
        if not force and cached_mem is not None and (now - last_ts) < cooldown:
            out = dict(cached_mem)
            out["from_cooldown"] = True
            return out

        if server.get("mock"):
            data = self._build_mock_server_data(server)
            with self._lock:
                self._mem_cache[sid] = data
                self._last_probe_ts[sid] = now
            self._maybe_flush_cache(sid, data)
            return data

        data = self._probe_real_ssh(server, projects)
        with self._lock:
            self._mem_cache[sid] = data
            self._last_probe_ts[sid] = now
        if data.get("online"):
            self._maybe_flush_cache(sid, data)
        return data

    def _build_offline_result(
        self, server_id: str, name: str, error_msg: str
    ) -> Dict[str, Any]:
        disk_cached = self._load_disk_cache(server_id)
        if disk_cached:
            res = dict(disk_cached)
            res["online"] = False
            res["cached"] = True
            res["error"] = error_msg
            return res
        return {
            "id": server_id,
            "name": name,
            "online": False,
            "cached": False,
            "mock": False,
            "cpu_pct": None,
            "fetched_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "error": error_msg,
            "gpus": [],
            "disks": [],
            "tmux": [],
            "runs_by_project": {},
        }

    # ------------------------------------------------------------------
    # Real SSH single compound read-only probe
    # ------------------------------------------------------------------
    def _probe_real_ssh(
        self, server: Dict[str, Any], projects: List[Dict[str, Any]]
    ) -> Dict[str, Any]:
        sid = server["id"]
        name = server.get("name", sid)
        ssh_host = server.get("ssh_host", "")
        if not ssh_host:
            return self._build_offline_result(sid, name, "未配置 ssh_host 别名")

        connect_timeout = int(self.settings.get("ssh_connect_timeout_sec", 4))
        total_timeout = int(self.settings.get("ssh_total_timeout_sec", 8))

        mounts = [d.get("mount", "/") for d in server.get("disks", []) if d.get("mount")]
        mount_cmd_parts = [
            'printf "MOUNT:%s|" {0}; df -Pk {0} 2>/dev/null | tail -n 1 || echo "NA"'.format(
                shlex.quote(m)
            )
            for m in mounts
        ]
        disk_cmd = "; ".join(mount_cmd_parts) if mount_cmd_parts else "true"

        default_rdir = server.get("remote_board_dir") or "~/.research_board"
        run_cmds = []
        for proj in projects:
            pid = proj["id"]
            rdir = proj.get("remote_board_dir") or default_rdir
            runs_file = os.path.join(rdir.rstrip("/"), pid, "runs.jsonl")
            if runs_file.startswith("~/"):
                qpath = '"$HOME/' + runs_file[2:].replace('"', '\\"') + '"'
            else:
                qpath = shlex.quote(runs_file)
            run_cmds.append(
                'echo "PROJ:{0}"; if [ -f {1} ]; then tail -n 80 {1}; fi'.format(pid, qpath)
            )
        runs_section_cmd = "; ".join(run_cmds) if run_cmds else "true"

        cpu_cmd = (
            "if [ -r /proc/stat ]; then "
            "awk '/^cpu /{print $2+$3+$4+$5+$6+$7+$8, $5+$6; exit}' /proc/stat; "
            "sleep 0.15; "
            "awk '/^cpu /{print $2+$3+$4+$5+$6+$7+$8, $5+$6; exit}' /proc/stat; "
            "fi"
        )

        compound_script = "\n".join(
            [
                'echo "===RB_WHO==="',
                "whoami 2>/dev/null || true",
                'echo "===RB_CPU==="',
                cpu_cmd,
                'echo "===RB_GPU==="',
                "nvidia-smi --query-gpu=index,uuid,name,memory.used,memory.total,utilization.gpu --format=csv,noheader,nounits 2>/dev/null || true",
                'echo "===RB_APPS==="',
                "nvidia-smi --query-compute-apps=gpu_uuid,pid,process_name,used_memory --format=csv,noheader,nounits 2>/dev/null || true",
                'echo "===RB_PS==="',
                "ps -eo pid=,user=,etimes=,args= 2>/dev/null || true",
                'echo "===RB_DISK==="',
                disk_cmd,
                'echo "===RB_TMUX==="',
                "tmux list-sessions -F '#{session_name}|#{session_windows}|#{session_created}|#{session_attached}' 2>/dev/null || true",
                'echo "===RB_RUNS==="',
                runs_section_cmd,
            ]
        )

        cmd = [
            "ssh",
            "-o",
            "BatchMode=yes",
            "-o",
            "ConnectTimeout={}".format(connect_timeout),
            ssh_host,
            "sh -s",
        ]
        try:
            proc = subprocess.run(
                cmd,
                input=compound_script,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                timeout=total_timeout,
            )
        except subprocess.TimeoutExpired:
            return self._build_offline_result(
                sid, name, "SSH 超时（>{}s），已回退上次缓存".format(total_timeout)
            )
        except Exception as exc:
            return self._build_offline_result(sid, name, "SSH 执行失败: {}".format(exc))

        if proc.returncode != 0:
            err = (proc.stderr or "").strip().splitlines()
            short_err = err[-1] if err else "退出码 {}".format(proc.returncode)
            if "Permission denied" in proc.stderr or "passphrase" in proc.stderr.lower():
                short_err = "免密认证失败（请检查 ssh-agent 或 ~/.ssh/config 密钥配置）"
            elif "Host key verification failed" in proc.stderr:
                short_err = "首次连接需先在终端手动 ssh {} 确认主机指纹".format(ssh_host)
            return self._build_offline_result(sid, name, short_err)

        return self._parse_compound_output(server, proc.stdout)

    def _parse_compound_output(
        self, server: Dict[str, Any], raw: str
    ) -> Dict[str, Any]:
        sections: Dict[str, List[str]] = {
            "WHO": [],
            "CPU": [],
            "GPU": [],
            "APPS": [],
            "PS": [],
            "DISK": [],
            "TMUX": [],
            "RUNS": [],
        }
        current = None
        for line in raw.splitlines():
            if line.startswith("===RB_") and line.endswith("==="):
                key = line[6:-3]
                if key in sections:
                    current = key
                continue
            if current is not None:
                sections[current].append(line)

        remote_user = (sections["WHO"][0].strip() if sections["WHO"] else "") or ""

        # Parse overall CPU %
        cpu_pct: Optional[int] = None
        cpu_samples = [ln.strip().split() for ln in sections["CPU"] if len(ln.strip().split()) == 2]
        if len(cpu_samples) >= 2:
            try:
                t1, i1 = int(cpu_samples[0][0]), int(cpu_samples[0][1])
                t2, i2 = int(cpu_samples[1][0]), int(cpu_samples[1][1])
                dt = max(1, t2 - t1)
                di = max(0, i2 - i1)
                cpu_pct = max(0, min(100, int(round((dt - di) * 100.0 / dt))))
            except ValueError:
                cpu_pct = None

        # Parse ps table: pid -> {user, elapsed_sec, args}
        ps_map: Dict[int, Dict[str, Any]] = {}
        for line in sections["PS"]:
            parts = line.strip().split(None, 3)
            if len(parts) >= 3 and parts[0].isdigit():
                pid = int(parts[0])
                elapsed = int(parts[2]) if parts[2].isdigit() else 0
                ps_map[pid] = {
                    "user": parts[1],
                    "elapsed_sec": elapsed,
                    "args": parts[3] if len(parts) > 3 else "",
                }

        # Parse tmux
        tmux_list: List[Dict[str, Any]] = []
        active_tmux_names = set()
        now_ts = int(time.time())
        for line in sections["TMUX"]:
            parts = line.strip().split("|")
            if not parts or not parts[0]:
                continue
            tname = parts[0]
            active_tmux_names.add(tname)
            created = int(parts[2]) if len(parts) > 2 and parts[2].isdigit() else now_ts
            tmux_list.append(
                {
                    "name": tname,
                    "windows": int(parts[1]) if len(parts) > 1 and parts[1].isdigit() else 1,
                    "uptime": self._format_duration(max(0, now_ts - created)),
                    "attached": len(parts) > 3 and parts[3] == "1",
                    "attach_cmd": "ssh -t {} \"tmux attach -t {}\"".format(
                        server.get("ssh_host", ""), shlex.quote(tname)
                    ),
                }
            )

        # Parse runs.jsonl per project + live PID/tmux check
        runs_by_project: Dict[str, List[Dict[str, Any]]] = {}
        active_pid_to_run: Dict[int, Dict[str, Any]] = {}
        active_gpu_to_run: Dict[int, Dict[str, Any]] = {}
        cur_pid: Optional[str] = None
        merged_runs: Dict[str, Dict[str, Dict[str, Any]]] = {}
        for line in sections["RUNS"]:
            if line.startswith("PROJ:"):
                cur_pid = line[5:].strip()
                merged_runs.setdefault(cur_pid, {})
                continue
            if not cur_pid or not line.strip():
                continue
            try:
                rec = json.loads(line)
            except Exception:
                continue
            rid = rec.get("run_id")
            if not rid:
                continue
            existing = merged_runs[cur_pid].get(rid, {})
            existing.update(rec)
            existing["project_id"] = cur_pid
            existing["server"] = server["id"]
            existing["ssh_host"] = server.get("ssh_host", "")
            existing["exp_label"] = self._short_run_label(rid)
            merged_runs[cur_pid][rid] = existing

        for pid, rmap in merged_runs.items():
            items = list(rmap.values())
            for r in items:
                if r.get("status") == "running":
                    rpid = r.get("pid")
                    rtmux = r.get("tmux_session")
                    pid_alive = isinstance(rpid, int) and rpid in ps_map
                    tmux_alive = bool(rtmux) and rtmux in active_tmux_names
                    if not pid_alive and not tmux_alive:
                        r["live_status"] = "interrupted"
                        r["live_warning"] = "PID 与 tmux 会话均已消失，疑似异常中断"
                        r["error_summary"] = r["live_warning"]
                    else:
                        r["live_status"] = "running"
                        if isinstance(rpid, int):
                            active_pid_to_run[rpid] = r
                        for gtok in str(r.get("gpus") or "").replace(" ", "").split(","):
                            if gtok.isdigit():
                                active_gpu_to_run[int(gtok)] = r
                elif r.get("status") == "failed":
                    r["error_summary"] = self._extract_error_summary(r)
            items.sort(key=lambda x: x.get("started_at", ""), reverse=True)
            runs_by_project[pid] = items

        # Parse GPUs + compute 4-state ('idle' / 'mine' / 'err' / 'others')
        gpus: List[Dict[str, Any]] = []
        uuid_to_gpu: Dict[str, Dict[str, Any]] = {}
        for line in sections["GPU"]:
            cols = [c.strip() for c in line.split(",")]
            if len(cols) < 6:
                continue
            try:
                idx = int(cols[0])
                mem_used_gb = round(float(cols[3]) / 1024.0, 1)
                mem_total_gb = round(float(cols[4]) / 1024.0, 1)
                util = int(float(cols[5]))
            except ValueError:
                continue
            is_idle = mem_used_gb < 1.0 and util < 5
            gobj: Dict[str, Any] = {
                "index": idx,
                "name": self._short_gpu_name(cols[2]),
                "mem_used_gb": mem_used_gb,
                "mem_total_gb": mem_total_gb,
                "util_pct": util,
                "state": "idle" if is_idle else "others",
                "owner_label": "",
                "owner_elapsed": "",
                "project_id": None,
                "run_id": None,
                "exp_label": "",
                "pid": None,
                "command": "",
                "tmux_session": "",
                "processes": [],
            }
            gpus.append(gobj)
            uuid_to_gpu[cols[1]] = gobj

        for line in sections["APPS"]:
            cols = [c.strip() for c in line.split(",")]
            if len(cols) < 4:
                continue
            gobj = uuid_to_gpu.get(cols[0])
            if not gobj:
                continue
            pid = int(cols[1]) if cols[1].isdigit() else -1
            mem_gb = 0.0
            try:
                mem_gb = round(float(cols[3]) / 1024.0, 1)
            except ValueError:
                pass
            pinfo = ps_map.get(pid, {})
            puser = pinfo.get("user", "?")
            full_args = (pinfo.get("args") or cols[2] or "").strip()
            short_cmd = self._shorten_cmd(full_args)
            elapsed = self._format_duration(pinfo.get("elapsed_sec", 0))
            matched_run = active_pid_to_run.get(pid)
            if not matched_run and remote_user and puser == remote_user:
                matched_run = active_gpu_to_run.get(gobj["index"])
            matched_proj = matched_run.get("project_id") if matched_run else None
            is_mine = bool(matched_run) or (bool(remote_user) and puser == remote_user)

            gobj["processes"].append(
                {
                    "pid": pid,
                    "user": puser,
                    "cmd": short_cmd,
                    "elapsed": elapsed,
                    "mem_gb": mem_gb,
                    "is_mine": is_mine,
                    "project_id": matched_proj,
                }
            )
            if is_mine:
                gobj["state"] = "mine"
                gobj["project_id"] = matched_proj or gobj.get("project_id")
                gobj["run_id"] = (matched_run.get("run_id") if matched_run else None) or gobj.get("run_id")
                gobj["exp_label"] = (matched_run.get("exp_label") if matched_run else "") or short_cmd
                gobj["owner_label"] = gobj["exp_label"]
                gobj["owner_elapsed"] = elapsed
                gobj["pid"] = pid if pid > 0 else gobj.get("pid")
                gobj["command"] = (matched_run.get("command") if matched_run else "") or full_args[:120]
                gobj["tmux_session"] = (matched_run.get("tmux_session") if matched_run else "") or ""
            elif gobj["state"] not in ("mine", "err"):
                gobj["state"] = "others"
                if not gobj["owner_label"]:
                    gobj["owner_label"] = "{}/{}".format(puser, short_cmd) if puser != "?" else short_cmd
                    gobj["owner_elapsed"] = elapsed
                    gobj["pid"] = pid if pid > 0 else None
                    gobj["command"] = full_args[:100]

        # Parse Disks (with primary flag)
        disk_cfgs = [d for d in server.get("disks", []) if "mount" in d]
        has_explicit_primary = any(d.get("primary") for d in disk_cfgs)
        disk_cfg_map = {d["mount"]: (i, d) for i, d in enumerate(disk_cfgs)}
        disks: List[Dict[str, Any]] = []
        for line in sections["DISK"]:
            if not line.startswith("MOUNT:"):
                continue
            head, _, rest = line.partition("|")
            mount = head[6:]
            idx, cfg = disk_cfg_map.get(mount, (99, {}))
            is_primary = bool(cfg.get("primary")) if has_explicit_primary else (idx == 0)
            warn_gb = float(cfg.get("warn_gb", 50))
            danger_gb = float(cfg.get("danger_gb", 10))
            cols = rest.strip().split()
            if len(cols) >= 5 and cols[1].isdigit() and cols[3].isdigit():
                total_gb = round(int(cols[1]) / (1024.0 * 1024.0), 1)
                avail_gb = round(int(cols[3]) / (1024.0 * 1024.0), 1)
                used_pct = cols[4]
                level = "ok"
                if avail_gb <= danger_gb:
                    level = "danger"
                elif avail_gb <= warn_gb:
                    level = "warn"
                disks.append(
                    {
                        "mount": mount,
                        "primary": is_primary,
                        "avail_gb": avail_gb,
                        "total_gb": total_gb,
                        "used_pct": used_pct,
                        "level": level,
                        "warn_gb": warn_gb,
                        "danger_gb": danger_gb,
                    }
                )
            else:
                disks.append(
                    {
                        "mount": mount,
                        "primary": is_primary,
                        "avail_gb": None,
                        "total_gb": None,
                        "used_pct": "N/A",
                        "level": "unknown",
                    }
                )

        return {
            "id": server["id"],
            "name": server.get("name", server["id"]),
            "ssh_host": server.get("ssh_host", ""),
            "online": True,
            "cached": False,
            "mock": False,
            "cpu_pct": cpu_pct,
            "fetched_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "error": None,
            "gpus": gpus,
            "disks": disks,
            "tmux": tmux_list,
            "runs_by_project": runs_by_project,
        }

    # ------------------------------------------------------------------
    # On-demand log tail (whitelist validated by server.py before calling)
    # ------------------------------------------------------------------
    def fetch_log_tail(
        self, server: Dict[str, Any], log_path: str, lines: int = 100
    ) -> Dict[str, Any]:
        if server.get("mock"):
            return {
                "ok": True,
                "log_path": log_path,
                "lines": self._build_mock_log(log_path),
                "fetched_at": datetime.now().strftime("%H:%M:%S"),
            }
        ssh_host = server.get("ssh_host", "")
        if not ssh_host:
            return {"ok": False, "error": "服务器未配置 ssh_host", "lines": []}
        connect_timeout = int(self.settings.get("ssh_connect_timeout_sec", 4))
        total_timeout = int(self.settings.get("ssh_total_timeout_sec", 8))
        n = max(10, min(300, int(lines)))
        if log_path.startswith("~/"):
            qpath = '"$HOME/' + log_path[2:].replace('"', '\\"') + '"'
        else:
            qpath = shlex.quote(log_path)
        remote_cmd = "if [ -f {0} ]; then tail -n {1} -- {0}; else echo '__RB_LOG_NOT_FOUND__'; fi".format(
            qpath, n
        )
        cmd = [
            "ssh",
            "-o",
            "BatchMode=yes",
            "-o",
            "ConnectTimeout={}".format(connect_timeout),
            ssh_host,
            remote_cmd,
        ]
        try:
            proc = subprocess.run(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                timeout=total_timeout,
            )
            if proc.returncode != 0:
                return {
                    "ok": False,
                    "error": (proc.stderr or "").strip() or "SSH 读取日志失败",
                    "lines": [],
                }
            if "__RB_LOG_NOT_FOUND__" in proc.stdout:
                return {
                    "ok": False,
                    "error": "远端日志文件不存在: {}".format(log_path),
                    "lines": [],
                }
            return {
                "ok": True,
                "log_path": log_path,
                "lines": proc.stdout.splitlines(),
                "fetched_at": datetime.now().strftime("%H:%M:%S"),
            }
        except subprocess.TimeoutExpired:
            return {"ok": False, "error": "读取远端日志超时", "lines": []}
        except Exception as exc:
            return {"ok": False, "error": str(exc), "lines": []}

    # ------------------------------------------------------------------
    # Helpers & Step 1 V2 Mock Data
    # ------------------------------------------------------------------
    @staticmethod
    def _short_gpu_name(raw: str) -> str:
        s = (raw or "").strip()
        for prefix in ("NVIDIA GeForce ", "NVIDIA ", "Tesla "):
            if s.startswith(prefix):
                s = s[len(prefix):]
        s = s.replace("-SXM4-80GB", " 80G").replace("-PCIE-80GB", " 80G").replace("-SXM4-40GB", " 40G")
        return s[:18]

    @staticmethod
    def _short_run_label(run_id: str) -> str:
        parts = str(run_id or "").split("_")
        if len(parts) >= 3 and len(parts[0]) == 8 and parts[0].isdigit() and len(parts[1]) == 4 and parts[1].isdigit():
            return "_".join(parts[2:])
        return str(run_id or "")

    @staticmethod
    def _extract_error_summary(rec: Dict[str, Any]) -> str:
        if rec.get("error_summary"):
            return str(rec["error_summary"])
        if rec.get("live_warning"):
            return str(rec["live_warning"])
        tail = rec.get("error_tail") or []
        if isinstance(tail, list):
            for ln in reversed(tail):
                s = str(ln).strip()
                if s and not s.startswith("["):
                    return s[:140]
            if tail:
                return str(tail[-1]).strip()[:140]
        code = rec.get("exit_code")
        return "进程非零退出（exit_code={}）".format(code) if code is not None else "运行异常退出"

    @staticmethod
    def _shorten_cmd(args: str) -> str:
        s = (args or "").strip()
        if not s:
            return "proc"
        parts = s.split()
        base = os.path.basename(parts[0])
        if base in ("python", "python3", "bash", "sh", "torchrun") and len(parts) > 1:
            for tok in parts[1:]:
                if not tok.startswith("-"):
                    base = os.path.basename(tok)
                    break
        return base[:22]

    @staticmethod
    def _format_duration(seconds: int) -> str:
        if seconds < 60:
            return "{}s".format(seconds)
        mins, sec = divmod(seconds, 60)
        hrs, mins = divmod(mins, 60)
        if hrs > 0:
            return "{}h{}m".format(hrs, mins) if mins else "{}h".format(hrs)
        return "{}m".format(mins)

    def _build_mock_server_data(self, server: Dict[str, Any]) -> Dict[str, Any]:
        sid = server["id"]
        now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        if sid == "gpu-3090":
            return {
                "id": sid,
                "name": server.get("name", sid),
                "ssh_host": server.get("ssh_host", "mock-gpu-3090"),
                "online": True,
                "cached": False,
                "mock": True,
                "cpu_pct": 24,
                "fetched_at": now_str,
                "error": None,
                "gpus": [
                    {
                        "index": 0,
                        "name": "RTX 3090",
                        "mem_used_gb": 0.0,
                        "mem_total_gb": 24.0,
                        "util_pct": 0,
                        "state": "idle",
                        "owner_label": "",
                        "owner_elapsed": "",
                        "project_id": None,
                        "run_id": None,
                        "exp_label": "",
                        "pid": None,
                        "command": "",
                        "tmux_session": "",
                        "processes": [],
                    },
                    {
                        "index": 1,
                        "name": "RTX 3090",
                        "mem_used_gb": 9.8,
                        "mem_total_gb": 24.0,
                        "util_pct": 94,
                        "state": "mine",
                        "owner_label": "dev40_s1",
                        "owner_elapsed": "2h14m",
                        "project_id": "sdft-paper",
                        "run_id": "20261207_0955_dev40_s1",
                        "exp_label": "dev40_s1",
                        "pid": 48211,
                        "command": "bash run_s1.sh --split dev40 --seed 42 --lr 2e-5",
                        "tmux_session": "bp_s1_drv",
                        "processes": [
                            {"pid": 48211, "user": "me", "cmd": "sdft_train.py", "elapsed": "2h14m", "mem_gb": 9.8, "is_mine": True, "project_id": "sdft-paper"}
                        ],
                    },
                    {
                        "index": 2,
                        "name": "RTX 3090",
                        "mem_used_gb": 20.3,
                        "mem_total_gb": 24.0,
                        "util_pct": 0,
                        "state": "others",
                        "owner_label": "alice/llm-infer",
                        "owner_elapsed": "6h29m",
                        "project_id": None,
                        "run_id": None,
                        "exp_label": "",
                        "pid": 31094,
                        "command": "python llm_infer.py --port 8012",
                        "tmux_session": "",
                        "processes": [
                            {"pid": 31094, "user": "alice", "cmd": "llm-infer", "elapsed": "6h29m", "mem_gb": 20.2, "is_mine": False}
                        ],
                    },
                    {
                        "index": 3,
                        "name": "RTX 3090",
                        "mem_used_gb": 13.4,
                        "mem_total_gb": 24.0,
                        "util_pct": 100,
                        "state": "others",
                        "owner_label": "alice/bench-probe",
                        "owner_elapsed": "4h29m",
                        "project_id": None,
                        "run_id": None,
                        "exp_label": "",
                        "pid": 35920,
                        "command": "python bench_probe.py --split full",
                        "tmux_session": "",
                        "processes": [
                            {"pid": 35920, "user": "alice", "cmd": "bench-probe", "elapsed": "4h29m", "mem_gb": 13.4, "is_mine": False}
                        ],
                    },
                ],
                "disks": [
                    {"mount": "/data", "primary": True, "avail_gb": 50.0, "total_gb": 1800.0, "used_pct": "97%", "level": "warn", "warn_gb": 80, "danger_gb": 25},
                    {"mount": "/home", "primary": False, "avail_gb": 0.0, "total_gb": 100.0, "used_pct": "100%", "level": "danger", "warn_gb": 10, "danger_gb": 2},
                ],
                "tmux": [
                    {"name": "bp_s1_drv", "windows": 2, "uptime": "2h14m", "attached": False, "attach_cmd": 'ssh -t mock-gpu-3090 "tmux attach -t bp_s1_drv"'},
                ],
                "runs_by_project": {
                    "sdft-paper": [
                        {
                            "run_id": "20261207_0955_dev40_s1",
                            "exp_label": "dev40_s1",
                            "project_id": "sdft-paper",
                            "status": "running",
                            "live_status": "running",
                            "started_at": "2026-12-07 09:55:12",
                            "duration": "2h14m",
                            "server": sid,
                            "ssh_host": "mock-gpu-3090",
                            "gpus": "1",
                            "pid": 48211,
                            "tmux_session": "bp_s1_drv",
                            "command": "bash run_s1.sh --split dev40 --seed 42 --lr 2e-5",
                            "log_path": "/data/YOUR_NAME/research_board/sdft-paper/logs/20261207_0955_dev40_s1.log",
                        },
                        {
                            "run_id": "20261207_1042_s1_bs4_oom",
                            "exp_label": "s1_bs4_oom",
                            "project_id": "sdft-paper",
                            "status": "failed",
                            "exit_code": 1,
                            "started_at": "2026-12-07 10:42:00",
                            "duration": "11m44s",
                            "server": sid,
                            "ssh_host": "mock-gpu-3090",
                            "gpus": "0",
                            "pid": 41008,
                            "tmux_session": "bp_s1_bs4",
                            "command": "bash run_s1.sh --split dev40 --micro_bs 4 --lr 2e-5",
                            "error_summary": "CUDA out of memory: Tried to allocate 1.84 GiB (GPU 0; 23.69 GiB total)",
                            "log_path": "/data/YOUR_NAME/research_board/sdft-paper/logs/20261207_0218_s1_bs32_oom.log",
                        },
                    ],
                },
            }

        # gpu-a800 mock
        return {
            "id": sid,
            "name": server.get("name", sid),
            "ssh_host": server.get("ssh_host", "mock-gpu-a800"),
            "online": True,
            "cached": False,
            "mock": True,
            "cpu_pct": 14,
            "fetched_at": now_str,
            "error": None,
            "gpus": [
                {
                    "index": 0,
                    "name": "A800 80G",
                    "mem_used_gb": 14.8,
                    "mem_total_gb": 80.0,
                    "util_pct": 91,
                    "state": "mine",
                    "owner_label": "fsdp2_sft",
                    "owner_elapsed": "38m",
                    "project_id": "cs336-r1",
                    "run_id": "20261207_1930_fsdp2_sft",
                    "exp_label": "fsdp2_sft",
                    "pid": 22310,
                    "command": "torchrun --nproc_per_node=1 train_fsdp2.py --micro_bs 2 --grad_accum 8 --lr 2e-5",
                    "tmux_session": "fsdp_r1",
                    "processes": [
                        {"pid": 22310, "user": "me", "cmd": "train_fsdp2.py", "elapsed": "38m", "mem_gb": 14.8, "is_mine": True, "project_id": "cs336-r1"}
                    ],
                },
                {
                    "index": 1,
                    "name": "A800 80G",
                    "mem_used_gb": 11.2,
                    "mem_total_gb": 80.0,
                    "util_pct": 92,
                    "state": "mine",
                    "owner_label": "s1_kl01_ablation",
                    "owner_elapsed": "52m",
                    "project_id": "sdft-paper",
                    "run_id": "20261207_1015_s1_kl01_ablation",
                    "exp_label": "s1_kl01_ablation",
                    "pid": 24118,
                    "command": "bash run_s1.sh --split dev40 --kl 0.1 --seed 42",
                    "tmux_session": "s1_kl01",
                    "processes": [
                        {"pid": 24118, "user": "me", "cmd": "sdft_kl01.py", "elapsed": "52m", "mem_gb": 11.2, "is_mine": True, "project_id": "sdft-paper"}
                    ],
                },
                {
                    "index": 2,
                    "name": "A800 80G",
                    "mem_used_gb": 0.0,
                    "mem_total_gb": 80.0,
                    "util_pct": 0,
                    "state": "idle",
                    "owner_label": "",
                    "owner_elapsed": "",
                    "project_id": None,
                    "run_id": None,
                    "exp_label": "",
                    "pid": None,
                    "command": "",
                    "tmux_session": "",
                    "processes": [],
                },
                {
                    "index": 3,
                    "name": "A800 80G",
                    "mem_used_gb": 46.2,
                    "mem_total_gb": 80.0,
                    "util_pct": 88,
                    "state": "others",
                    "owner_label": "bob/vllm-server",
                    "owner_elapsed": "14h8m",
                    "project_id": None,
                    "run_id": None,
                    "exp_label": "",
                    "pid": 19402,
                    "command": "python -m vllm.entrypoints.openai.api_server --tp 1",
                    "tmux_session": "",
                    "processes": [
                        {"pid": 19402, "user": "bob", "cmd": "vllm-server", "elapsed": "14h8m", "mem_gb": 46.2, "is_mine": False}
                    ],
                },
            ],
            "disks": [
                {"mount": "/data", "primary": True, "avail_gb": 642.5, "total_gb": 4000.0, "used_pct": "84%", "level": "ok", "warn_gb": 120, "danger_gb": 40},
                {"mount": "/home", "primary": False, "avail_gb": 38.2, "total_gb": 100.0, "used_pct": "62%", "level": "ok", "warn_gb": 10, "danger_gb": 2},
            ],
            "tmux": [
                {"name": "fsdp_r1", "windows": 1, "uptime": "38m", "attached": False, "attach_cmd": 'ssh -t mock-gpu-a800 "tmux attach -t fsdp_r1"'},
                {"name": "s1_kl01", "windows": 1, "uptime": "52m", "attached": False, "attach_cmd": 'ssh -t mock-gpu-a800 "tmux attach -t s1_kl01"'},
            ],
            "runs_by_project": {
                "sdft-paper": [
                    {
                        "run_id": "20261207_1015_s1_kl01_ablation",
                        "exp_label": "s1_kl01_ablation",
                        "project_id": "sdft-paper",
                        "status": "running",
                        "live_status": "running",
                        "started_at": "2026-12-07 10:15:00",
                        "duration": "52m",
                        "server": sid,
                        "ssh_host": "mock-gpu-a800",
                        "gpus": "1",
                        "pid": 24118,
                        "tmux_session": "s1_kl01",
                        "command": "bash run_s1.sh --split dev40 --kl 0.1 --seed 42",
                        "log_path": "/data/YOUR_NAME/research_board/sdft-paper/logs/20261207_1015_s1_kl01_ablation.log",
                    }
                ],
                "cs336-r1": [
                    {
                        "run_id": "20261207_1930_fsdp2_sft",
                        "exp_label": "fsdp2_sft",
                        "project_id": "cs336-r1",
                        "status": "running",
                        "live_status": "running",
                        "started_at": "2026-12-07 19:30:05",
                        "duration": "38m",
                        "server": sid,
                        "ssh_host": "mock-gpu-a800",
                        "gpus": "0",
                        "pid": 22310,
                        "tmux_session": "fsdp_r1",
                        "command": "torchrun --nproc_per_node=1 train_fsdp2.py --micro_bs 2 --grad_accum 8 --lr 2e-5",
                        "log_path": "/data/YOUR_NAME/research_board/cs336-r1/logs/20261207_1930_fsdp2_sft.log",
                    }
                ]
            },
        }

    @staticmethod
    def _build_mock_log(log_path: str) -> List[str]:
        if "oom" in log_path.lower():
            return [
                "[2026-12-07 02:18:04] INFO Launching SDFT S1 training | git=9c21a0f (dirty=True)",
                "[2026-12-07 02:18:11] INFO Model loaded on GPU 0,1 | dtype=bf16 | micro_bs=4 | max_len=8192",
                "[2026-12-07 02:25:19] INFO Step 25/240 | loss=1.635 | kl=0.65 | peak_vram=22.9 GiB",
                "[2026-12-07 02:29:40] WARN Long sequence: len=8612 tokens (doc_id=dev40_019)",
                "Traceback (most recent call last):",
                '  File "sdft_train.py", line 284, in train_step',
                "    logits = model(input_ids=batch['input_ids']).logits",
                "torch.cuda.OutOfMemoryError: CUDA out of memory. Tried to allocate 1.84 GiB (GPU 0; 23.69 GiB total)",
                "[2026-12-07 02:29:44] ERROR Process exited with code 1",
            ]
        return [
            "[INFO] Loaded dataset cleanly | seed=42 | dtype=bf16",
            "[INFO] Step 001/120 | loss=2.481 | grad_norm=0.84 | step_time=15.4s | vram=9.7 GiB",
            "[INFO] Step 040/120 | loss=1.305 | kl=0.49 | grad_norm=0.31 | step_time=15.9s | vram=9.8 GiB",
            "[INFO] Checkpoint saved -> outputs/s1_dev40/ckpt_step_040",
            "[INFO] Evaluation summary: valid=40/40 | score=74.8% | truncation_rate=2.1%",
            "[INFO] Run completed cleanly with exit_code=0",
        ]
