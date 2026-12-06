#!/usr/bin/env python3
"""Remote GPU/Disk/tmux/runs.jsonl probe with single compound SSH & throttled cache.

100% Python 3.8+ standard library. Zero background threads or idle CPU.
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
from typing import Any, Dict, List, Optional, Tuple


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
        self._last_flush_ts: Dict[str, float] = {}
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
        sig_obj = {
            "online": payload.get("online"),
            "disks": payload.get("disks"),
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
        now = time.time()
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
            self._last_flush_ts[server_id] = now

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
        """Probe requested servers concurrently (only on-demand, zero polling)."""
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
        mount_cmd_parts = []
        for m in mounts:
            qm = shlex.quote(m)
            mount_cmd_parts.append(
                'printf "MOUNT:%s|" {0}; df -Pk {0} 2>/dev/null | tail -n 1 || echo "NA"'.format(qm)
            )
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
                'echo "PROJ:{0}"; if [ -f {1} ]; then tail -n 120 {1}; fi'.format(
                    pid, qpath
                )
            )
        runs_section_cmd = "; ".join(run_cmds) if run_cmds else "true"

        compound_script = "\n".join(
            [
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

        # Parse GPUs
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
            gobj = {
                "index": idx,
                "name": cols[2],
                "mem_used_gb": mem_used_gb,
                "mem_total_gb": mem_total_gb,
                "util_pct": util,
                "idle": mem_used_gb < 1.0 and util < 5,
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
            short_cmd = self._shorten_cmd(pinfo.get("args") or cols[2])
            gobj["processes"].append(
                {
                    "pid": pid,
                    "user": pinfo.get("user", "?"),
                    "cmd": short_cmd,
                    "elapsed": self._format_duration(pinfo.get("elapsed_sec", 0)),
                    "mem_gb": mem_gb,
                }
            )
            gobj["idle"] = False

        # Parse Disks
        disk_cfg_map = {d["mount"]: d for d in server.get("disks", []) if "mount" in d}
        disks: List[Dict[str, Any]] = []
        for line in sections["DISK"]:
            if not line.startswith("MOUNT:"):
                continue
            head, _, rest = line.partition("|")
            mount = head[6:]
            cfg = disk_cfg_map.get(mount, {})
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
                        "avail_gb": None,
                        "total_gb": None,
                        "used_pct": "N/A",
                        "level": "unknown",
                    }
                )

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
            existing["server"] = server["id"]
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
                        r["live_warning"] = "PID 与 tmux 会话均已消失，疑似异常中断（只读检测，未篡改原记录）"
                    else:
                        r["live_status"] = "running"
            items.sort(key=lambda x: x.get("started_at", ""), reverse=True)
            runs_by_project[pid] = items

        return {
            "id": server["id"],
            "name": server.get("name", server["id"]),
            "ssh_host": server.get("ssh_host", ""),
            "online": True,
            "cached": False,
            "mock": False,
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
    # Helpers & Step 1 Mock Data
    # ------------------------------------------------------------------
    @staticmethod
    def _shorten_cmd(args: str) -> str:
        s = (args or "").strip()
        if len(s) > 48:
            return s[:45] + "..."
        return s

    @staticmethod
    def _format_duration(seconds: int) -> str:
        if seconds < 60:
            return "{}s".format(seconds)
        mins, sec = divmod(seconds, 60)
        hrs, mins = divmod(mins, 60)
        if hrs > 0:
            return "{}h {}m".format(hrs, mins)
        return "{}m {}s".format(mins, sec)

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
                "fetched_at": now_str,
                "error": None,
                "gpus": [
                    {
                        "index": 0,
                        "name": "RTX 3090",
                        "mem_used_gb": 0.0,
                        "mem_total_gb": 24.0,
                        "util_pct": 0,
                        "idle": True,
                        "processes": [],
                    },
                    {
                        "index": 1,
                        "name": "RTX 3090",
                        "mem_used_gb": 9.8,
                        "mem_total_gb": 24.0,
                        "util_pct": 94,
                        "idle": False,
                        "processes": [
                            {
                                "pid": 48211,
                                "user": "me",
                                "cmd": "sdft_train.py --stage dev40 (本项目)",
                                "elapsed": "2h 14m",
                                "mem_gb": 9.8,
                                "project_id": "sdft-paper",
                            }
                        ],
                    },
                    {
                        "index": 2,
                        "name": "RTX 3090",
                        "mem_used_gb": 20.3,
                        "mem_total_gb": 24.0,
                        "util_pct": 0,
                        "idle": False,
                        "processes": [
                            {
                                "pid": 31094,
                                "user": "alice",
                                "cmd": "alice/llm-infer",
                                "elapsed": "6h 29m",
                                "mem_gb": 20.2,
                            }
                        ],
                    },
                    {
                        "index": 3,
                        "name": "RTX 3090",
                        "mem_used_gb": 13.4,
                        "mem_total_gb": 24.0,
                        "util_pct": 100,
                        "idle": False,
                        "processes": [
                            {
                                "pid": 35920,
                                "user": "alice",
                                "cmd": "alice/bench-probe",
                                "elapsed": "4h 29m",
                                "mem_gb": 13.4,
                            }
                        ],
                    },
                ],
                "disks": [
                    {
                        "mount": "/data",
                        "avail_gb": 50.0,
                        "total_gb": 1800.0,
                        "used_pct": "97%",
                        "level": "warn",
                        "warn_gb": 80,
                        "danger_gb": 25,
                    },
                    {
                        "mount": "/home",
                        "avail_gb": 0.0,
                        "total_gb": 100.0,
                        "used_pct": "100%",
                        "level": "danger",
                        "warn_gb": 10,
                        "danger_gb": 2,
                        "hint": "不要往 /home 写文件",
                    },
                ],
                "tmux": [
                    {
                        "name": "bp_s1_drv",
                        "windows": 2,
                        "uptime": "2h 14m",
                        "attached": False,
                        "project_id": "sdft-paper",
                        "attach_cmd": "ssh -t mock-gpu-3090 \"tmux attach -t bp_s1_drv\"",
                    },
                    {
                        "name": "fsdp_debug",
                        "windows": 1,
                        "uptime": "45m 10s",
                        "attached": False,
                        "project_id": "cs336-r1",
                        "attach_cmd": "ssh -t mock-gpu-3090 \"tmux attach -t fsdp_debug\"",
                    },
                ],
                "runs_by_project": {
                    "cs336-r1": [
                        {
                            "run_id": "20261206_1920_fsdp_mem",
                            "project_id": "cs336-r1",
                            "run_type": "smoke",
                            "status": "done",
                            "exit_code": 0,
                            "started_at": "2026-12-06 19:20:04",
                            "finished_at": "2026-12-06 19:26:18",
                            "duration": "6m 14s",
                            "server": sid,
                            "gpus": "0,1",
                            "pid": 44102,
                            "tmux_session": "fsdp_debug",
                            "git_commit": "e41f8b2",
                            "git_dirty": False,
                            "command": "torchrun --nproc_per_node=2 train_fsdp2.py --smoke --micro_bs 1 --grad_accum 8",
                            "log_path": "/data/YOUR_NAME/research_board/cs336-r1/logs/20261206_1920_fsdp_mem.log",
                            "error_tail": [],
                        }
                    ],
                    "sdft-paper": [
                        {
                            "run_id": "20261206_0955_dev40_s1",
                            "project_id": "sdft-paper",
                            "run_type": "formal",
                            "status": "running",
                            "live_status": "running",
                            "started_at": "2026-12-06 09:55:12",
                            "duration": "2h 14m (运行中)",
                            "server": sid,
                            "gpus": "1",
                            "pid": 48211,
                            "tmux_session": "bp_s1_drv",
                            "git_commit": "9c21a0f",
                            "git_dirty": False,
                            "command": "bash run_s1.sh --split dev40 --port 8441 --seed 42 --lr 2e-5",
                            "log_path": "/data/YOUR_NAME/research_board/sdft-paper/logs/20261206_0955_dev40_s1.log",
                            "error_tail": [],
                        },
                        {
                            "run_id": "20261206_0218_s1_bs32_oom",
                            "project_id": "sdft-paper",
                            "run_type": "formal",
                            "status": "failed",
                            "exit_code": 1,
                            "started_at": "2026-12-06 02:18:00",
                            "finished_at": "2026-12-06 02:29:44",
                            "duration": "11m 44s",
                            "server": sid,
                            "gpus": "0,1",
                            "pid": 41008,
                            "tmux_session": "bp_s1_night",
                            "git_commit": "9c21a0f",
                            "git_dirty": True,
                            "command": "bash run_s1.sh --split dev40 --micro_bs 4 --lr 2e-5",
                            "log_path": "/data/YOUR_NAME/research_board/sdft-paper/logs/20261206_0218_s1_bs32_oom.log",
                            "error_tail": [
                                "Step 42/240 | loss=1.412 | kl=0.58 | vram=23.4GB",
                                "Traceback (most recent call last):",
                                "  File \"sdft_train.py\", line 284, in train_step",
                                "    logits = model(input_ids=batch['input_ids']).logits",
                                "torch.cuda.OutOfMemoryError: CUDA out of memory. Tried to allocate 1.84 GiB (GPU 0; 23.69 GiB total capacity)",
                            ],
                        },
                        {
                            "run_id": "20261206_0410_ghost_killed",
                            "project_id": "sdft-paper",
                            "run_type": "smoke",
                            "status": "running",
                            "live_status": "interrupted",
                            "live_warning": "PID 与 tmux 会话均已消失，疑似异常中断（只读检测，未篡改原记录）",
                            "started_at": "2026-12-06 04:10:09",
                            "duration": "未知（已失联）",
                            "server": sid,
                            "gpus": "0",
                            "pid": 42519,
                            "tmux_session": "s1_probe_old",
                            "git_commit": "9c21a0f",
                            "git_dirty": False,
                            "command": "python score_dcd.py --split dev40 --stage s1",
                            "log_path": "/data/YOUR_NAME/research_board/sdft-paper/logs/20261206_0410_ghost_killed.log",
                            "error_tail": [],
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
            "fetched_at": now_str,
            "error": None,
            "gpus": [
                {"index": 0, "name": "A800 80GB", "mem_used_gb": 0.0, "mem_total_gb": 80.0, "util_pct": 0, "idle": True, "processes": []},
                {"index": 1, "name": "A800 80GB", "mem_used_gb": 0.0, "mem_total_gb": 80.0, "util_pct": 0, "idle": True, "processes": []},
                {"index": 2, "name": "A800 80GB", "mem_used_gb": 0.0, "mem_total_gb": 80.0, "util_pct": 0, "idle": True, "processes": []},
                {
                    "index": 3,
                    "name": "A800 80GB",
                    "mem_used_gb": 46.2,
                    "mem_total_gb": 80.0,
                    "util_pct": 88,
                    "idle": False,
                    "processes": [
                        {
                            "pid": 19402,
                            "user": "bob",
                            "cmd": "vllm.entrypoints.openai.api_server",
                            "elapsed": "14h 08m",
                            "mem_gb": 46.2,
                        }
                    ],
                },
            ],
            "disks": [
                {"mount": "/data", "avail_gb": 642.5, "total_gb": 4000.0, "used_pct": "84%", "level": "ok", "warn_gb": 120, "danger_gb": 40},
                {"mount": "/home", "avail_gb": 38.2, "total_gb": 100.0, "used_pct": "62%", "level": "ok", "warn_gb": 10, "danger_gb": 2},
            ],
            "tmux": [
                {
                    "name": "a800_eval_ready",
                    "windows": 1,
                    "uptime": "3h 12m",
                    "attached": False,
                    "project_id": "sdft-paper",
                    "attach_cmd": "ssh -t mock-gpu-a800 \"tmux attach -t a800_eval_ready\"",
                }
            ],
            "runs_by_project": {
                "sdft-paper": [
                    {
                        "run_id": "20261206_0612_a800_eval_kl02",
                        "project_id": "sdft-paper",
                        "run_type": "formal",
                        "status": "done",
                        "exit_code": 0,
                        "started_at": "2026-12-06 06:12:00",
                        "finished_at": "2026-12-06 06:58:21",
                        "duration": "46m 21s",
                        "server": sid,
                        "gpus": "0,1",
                        "pid": 20911,
                        "tmux_session": "a800_eval_ready",
                        "git_commit": "9c21a0f",
                        "git_dirty": False,
                        "command": "python eval_dcd.py --ckpt outputs/s1_kl02 --split dev40 --seed 42",
                        "log_path": "/data/YOUR_NAME/research_board/sdft-paper/logs/20261206_0612_a800_eval_kl02.log",
                        "error_tail": [],
                    }
                ]
            },
        }

    @staticmethod
    def _build_mock_log(log_path: str) -> List[str]:
        if "oom" in log_path.lower():
            return [
                "[2026-12-06 02:18:04] INFO Launching SDFT S1 training | git=9c21a0f (dirty=True)",
                "[2026-12-06 02:18:11] INFO Model loaded on GPU 0,1 | dtype=bf16 | micro_bs=4 | max_len=8192",
                "[2026-12-06 02:21:03] INFO Step 10/240 | loss=1.942 | kl=0.74 | peak_vram=21.8 GiB | 17.2s/step",
                "[2026-12-06 02:25:19] INFO Step 25/240 | loss=1.635 | kl=0.65 | peak_vram=22.9 GiB | 17.6s/step",
                "[2026-12-06 02:29:40] WARN Long sequence encountered: len=8612 tokens (doc_id=dev40_019)",
                "[2026-12-06 02:29:41] INFO Step 42/240 | loss=1.412 | kl=0.58 | vram=23.4 GiB",
                "Traceback (most recent call last):",
                "  File \"sdft_train.py\", line 284, in train_step",
                "    logits = model(input_ids=batch['input_ids']).logits",
                "  File \"/opt/conda/lib/python3.10/site-packages/torch/nn/modules/module.py\", line 1532, in _call_impl",
                "    return forward_call(*args, **kwargs)",
                "torch.cuda.OutOfMemoryError: CUDA out of memory. Tried to allocate 1.84 GiB (GPU 0; 23.69 GiB total capacity; 22.12 GiB already allocated)",
                "[2026-12-06 02:29:44] ERROR Process exited with code 1",
            ]
        return [
            "[INFO] Loaded config & dataset successfully | seed=42 | dtype=bf16",
            "[INFO] Step 001/120 | loss=2.481 | grad_norm=0.84 | step_time=15.4s | vram=9.7 GiB",
            "[INFO] Step 020/120 | loss=1.712 | kl=0.61 | grad_norm=0.42 | step_time=16.1s | vram=9.8 GiB",
            "[INFO] Step 040/120 | loss=1.305 | kl=0.49 | grad_norm=0.31 | step_time=15.9s | vram=9.8 GiB",
            "[INFO] Checkpoint saved -> outputs/s1_dev40/ckpt_step_040 (verified)",
            "[INFO] Evaluation summary: valid_items=40/40 | score=74.8% | truncation_rate=2.5%",
            "[INFO] Run completed cleanly with exit_code=0",
        ]
