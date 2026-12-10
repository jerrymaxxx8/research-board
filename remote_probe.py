#!/usr/bin/env python3
"""Remote GPU / Disk / tmux / runs.jsonl probe (V2).

- 100% Python 3.8+ standard library, zero background threads or polling.
- Single compound SSH round-trip per server (BatchMode=yes, strict timeouts).
- Strict zero-write disk cache when meaningful state signature is unchanged.
- GPU 4-state semantics: 'mine' (green), 'err' (red), 'others' (yellow), 'idle' (gray).
"""
from __future__ import annotations

import concurrent.futures
import hashlib
import json
import os
import re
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

    def evict_server_cache(self, server_id: str, remove_disk: bool = False) -> None:
        """Clear in-memory probe cache/cooldown (and optional disk snapshot) for a server."""
        with self._lock:
            self._mem_cache.pop(server_id, None)
            self._last_probe_ts.pop(server_id, None)
            self._last_flush_sig.pop(server_id, None)
        if remove_disk:
            path = self._cache_path(server_id)
            try:
                if os.path.isfile(path):
                    os.remove(path)
            except OSError:
                pass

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

        tmp = "{}.tmp.{}.{}".format(path, os.getpid(), threading.get_ident())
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
        cooldown = float(self.settings.get("remote_cooldown_sec", 30))
        now = time.time()

        with self._lock:
            last_ts = self._last_probe_ts.get(sid, 0.0)
            cached_mem = self._mem_cache.get(sid)
        if not force and cached_mem is not None and (now - last_ts) < cooldown:
            out = dict(cached_mem)
            out["from_cooldown"] = True
            return out

        if server.get("mock"):
            if server.get("mock_offline"):
                data = self._build_offline_result(
                    sid,
                    server.get("name", sid),
                    str(server.get("mock_offline_reason") or "SSH 连接超时（>4s）— 请检查 VPN 或网络"),
                )
            else:
                data = self._build_mock_server_data(server)
            with self._lock:
                self._mem_cache[sid] = data
                self._last_probe_ts[sid] = now
            if data.get("online"):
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
        now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        with self._lock:
            mem_cached = self._mem_cache.get(server_id)
        if mem_cached and (mem_cached.get("online") or mem_cached.get("cached")):
            cached_snap = mem_cached
        else:
            cached_snap = self._load_disk_cache(server_id)
        if cached_snap:
            res = dict(cached_snap)
            res["online"] = False
            res["cached"] = True
            res["error"] = error_msg
            res["attempted_at"] = now_str
            return res
        return {
            "id": server_id,
            "name": name,
            "online": False,
            "cached": False,
            "mock": False,
            "fetched_at": None,
            "attempted_at": now_str,
            "error": error_msg,
            "gpus": [],
            "disks": [],
            "tmux": [],
            "runs_by_project": {},
        }

    # ------------------------------------------------------------------
    # Real SSH single compound read-only probe
    # ------------------------------------------------------------------
    @staticmethod
    def _build_ssh_base_cmd(
        server: Dict[str, Any], connect_timeout: int
    ) -> tuple:
        """Build non-interactive SSH command prefix from ssh_host alias or structured ssh dict."""
        ssh_host = str(server.get("ssh_host") or "").strip()
        ssh_cfg = server.get("ssh") if isinstance(server.get("ssh"), dict) else {}
        base = [
            "ssh",
            "-o",
            "BatchMode=yes",
            "-o",
            "ConnectTimeout={}".format(connect_timeout),
        ]
        if ssh_host:
            if ssh_host.startswith("-"):
                return None, ""
            return base + ["--", ssh_host], ssh_host
        host = str(ssh_cfg.get("host") or "").strip()
        if not host or host.startswith("-"):
            return None, ""
        user = str(ssh_cfg.get("user") or "").strip()
        if user.startswith("-"):
            return None, ""
        port = ssh_cfg.get("port")
        key_path = str(ssh_cfg.get("key_path") or "").strip()
        proxy_jump = str(ssh_cfg.get("proxy_jump") or "").strip()
        if proxy_jump and not proxy_jump.startswith("-"):
            base += ["-J", proxy_jump]
        if key_path:
            base += ["-i", os.path.expanduser(key_path)]
        if port is not None and str(port).strip().isdigit():
            base += ["-p", str(int(str(port).strip()))]
        target = "{}@{}".format(user, host) if user else host
        return base + ["--", target], target

    @staticmethod
    def _build_tmux_attach_cmd(server: Dict[str, Any], session_name: str) -> str:
        return "tmux a -t {}".format(shlex.quote(session_name))

    def _probe_real_ssh(
        self, server: Dict[str, Any], projects: List[Dict[str, Any]]
    ) -> Dict[str, Any]:
        sid = server["id"]
        name = server.get("name", sid)
        connect_timeout = int(self.settings.get("ssh_connect_timeout_sec", 4))
        total_timeout = int(self.settings.get("ssh_total_timeout_sec", 8))
        ssh_base, ssh_target = self._build_ssh_base_cmd(server, connect_timeout)
        if not ssh_base:
            return self._build_offline_result(sid, name, "未配置 ssh_host 别名或 ssh.host")

        mounts = [d.get("mount", "/") for d in server.get("disks", []) if d.get("mount")]
        mount_cmd_parts = []
        for m in mounts:
            qraw = shlex.quote(m)
            if m == "~":
                qtarget = '"$HOME"'
            elif m.startswith("~/"):
                qtarget = '"$HOME"/' + shlex.quote(m[2:])
            else:
                qtarget = shlex.quote(m)
            mount_cmd_parts.append(
                'printf "MOUNT:%s|" {0}; _rb_df=$(df -Pk {1} 2>/dev/null | tail -n 1); '
                'if [ -n "$_rb_df" ]; then printf "%s\\n" "$_rb_df"; else echo "NA"; fi'.format(
                    qraw, qtarget
                )
            )
        disk_cmd = "; ".join(mount_cmd_parts) if mount_cmd_parts else "true"

        default_rdir = server.get("remote_board_dir") or "~/.research_board"
        run_cmds = []
        for proj in projects:
            pid = proj["id"]
            rdir = proj.get("remote_board_dir") or default_rdir
            runs_file = os.path.join(rdir.rstrip("/"), pid, "runs.jsonl")
            if runs_file.startswith("~/"):
                qpath = '"$HOME"/' + shlex.quote(runs_file[2:])
            else:
                qpath = shlex.quote(runs_file)
            run_cmds.append(
                'echo "PROJ:{0}"; if [ -f {1} ]; then tail -n 300 {1}; fi'.format(pid, qpath)
            )
        runs_section_cmd = "; ".join(run_cmds) if run_cmds else "true"

        compound_script = "\n".join(
            [
                'echo "===RB_WHO==="',
                "whoami 2>/dev/null || true",
                'echo "===RB_HOME==="',
                'printf "%s\\n" "$HOME"',
                'echo "===RB_GPU==="',
                "nvidia-smi --query-gpu=index,uuid,name,memory.used,memory.total,utilization.gpu --format=csv,noheader,nounits 2>/dev/null || true",
                'echo "===RB_APPS==="',
                "nvidia-smi --query-compute-apps=gpu_uuid,pid,process_name,used_memory --format=csv,noheader,nounits 2>/dev/null || true",
                'echo "===RB_CWD==="',
                'for _p in $(nvidia-smi --query-compute-apps=pid --format=csv,noheader,nounits 2>/dev/null | sort -u); do [ -n "$_p" ] && _c=$(readlink -f "/proc/$_p/cwd" 2>/dev/null || readlink "/proc/$_p/cwd" 2>/dev/null || true) && [ -n "$_c" ] && printf "%s|%s\\n" "$_p" "$_c"; done',
                'echo "===RB_PS==="',
                "ps -eo pid=,ppid=,user:32=,etimes=,args= 2>/dev/null || ps -eo pid=,ppid=,user=,etimes=,args= 2>/dev/null || true",
                'echo "===RB_DISK==="',
                disk_cmd,
                'echo "===RB_TMUX==="',
                "tmux list-sessions -F '#{session_name}|#{session_windows}|#{session_created}|#{session_attached}' 2>/dev/null || true",
                'echo "===RB_RUNS==="',
                runs_section_cmd,
            ]
        )

        cmd = ssh_base + ["sh -s"]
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
                sid, name, "SSH 连接超时（>{}s）— 请检查 VPN 或网络".format(total_timeout)
            )
        except Exception as exc:
            return self._build_offline_result(sid, name, "SSH 执行失败: {}".format(exc))

        if proc.returncode != 0:
            raw_err = proc.stderr or ""
            err_lines = raw_err.strip().splitlines()
            short_err = err_lines[-1] if err_lines else "退出码 {}".format(proc.returncode)
            low = raw_err.lower()
            if "permission denied" in low or "passphrase" in low:
                is_pw_auth = isinstance(server.get("ssh"), dict) and str(server["ssh"].get("auth") or "").lower() == "password"
                if is_pw_auth:
                    short_err = "密码认证机需先配置免密公钥才可实时看卡（SSH 复制与 AI 接入不受影响）"
                else:
                    short_err = "免密认证失败（请检查 ssh-agent 或 ~/.ssh/config 密钥配置）"
            elif "host key verification failed" in low:
                short_err = "首次连接需先在终端手动 ssh {} 确认主机指纹".format(ssh_target)
            elif "could not resolve hostname" in low:
                short_err = "无法解析主机名（请检查网络或 VPN）"
            elif "no route to host" in low or "network is unreachable" in low or "timed out" in low:
                short_err = "网络不可达或连接超时（请检查 VPN 或校网）"
            elif "connection refused" in low:
                short_err = "目标主机拒绝 SSH 连接（请检查端口或服务状态）"
            return self._build_offline_result(sid, name, short_err)

        return self._parse_compound_output(server, proc.stdout, projects)

    @staticmethod
    def _build_repo_rules(
        projects: List[Dict[str, Any]], remote_home: str
    ) -> List[tuple]:
        """Build longest-first list of (project_id, normalized_abs_dir) for Scheme B matching."""
        home_clean = remote_home.rstrip("/") if remote_home else ""
        rules: List[tuple] = []
        for proj in projects or []:
            pid = str(proj.get("id") or "").strip()
            if not pid:
                continue
            for raw in proj.get("remote_repos") or []:
                p = str(raw or "").strip()
                if not p:
                    continue
                if p.startswith("~/") and home_clean:
                    p = home_clean + p[1:]
                elif p == "~" and home_clean:
                    p = home_clean
                p = p.rstrip("/")
                # Ignore overly broad paths like '/' or bare $HOME so shared accounts never misclassify
                if not p or p == "/" or (home_clean and p == home_clean):
                    continue
                rules.append((pid, p))
        rules.sort(key=lambda x: len(x[1]), reverse=True)
        return rules

    @staticmethod
    def _match_project_by_repo(
        cwd: str, full_args: str, repo_rules: List[tuple]
    ) -> Optional[str]:
        if not repo_rules:
            return None
        cwd_clean = cwd.rstrip("/") if cwd else ""
        for pid, rpath in repo_rules:
            if cwd_clean and (cwd_clean == rpath or cwd_clean.startswith(rpath + "/")):
                return pid
        if full_args:
            for pid, rpath in repo_rules:
                if re.search(r"(?:^|[\s=\"'])" + re.escape(rpath) + r"(?:$|[\s/\"'])", full_args):
                    return pid
        return None

    def _parse_compound_output(
        self, server: Dict[str, Any], raw: str, projects: Optional[List[Dict[str, Any]]] = None
    ) -> Dict[str, Any]:
        sections: Dict[str, List[str]] = {
            "WHO": [],
            "HOME": [],
            "GPU": [],
            "APPS": [],
            "CWD": [],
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
        remote_home = (sections["HOME"][0].strip() if sections["HOME"] else "") or ""
        repo_rules = self._build_repo_rules(projects or [], remote_home)

        cwd_map: Dict[int, str] = {}
        for line in sections["CWD"]:
            if "|" not in line:
                continue
            p_raw, c_raw = line.split("|", 1)
            p_raw = p_raw.strip()
            c_raw = c_raw.strip()
            if p_raw.isdigit() and c_raw:
                cwd_map[int(p_raw)] = c_raw

        # Parse ps table: pid -> {ppid, user, elapsed_sec, args}
        ps_map: Dict[int, Dict[str, Any]] = {}
        for line in sections["PS"]:
            parts = line.strip().split(None, 4)
            if len(parts) >= 4 and parts[0].isdigit() and parts[1].isdigit():
                pid = int(parts[0])
                ppid = int(parts[1])
                elapsed = int(parts[3]) if parts[3].isdigit() else 0
                ps_map[pid] = {
                    "ppid": ppid,
                    "user": parts[2],
                    "elapsed_sec": elapsed,
                    "args": parts[4] if len(parts) > 4 else "",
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
                    "attach_cmd": self._build_tmux_attach_cmd(server, tname),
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
                if not r.get("finished_at") and r.get("ended_at"):
                    r["finished_at"] = r["ended_at"]
                if r.get("duration_sec") is not None:
                    try:
                        r["duration"] = self._format_duration(int(float(r["duration_sec"])))
                    except Exception:
                        pass
                elif r.get("duration"):
                    r["duration"] = self._normalize_duration_str(str(r["duration"]))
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
                        if pid_alive and ps_map[rpid].get("elapsed_sec") is not None:
                            r["duration"] = self._format_duration(int(ps_map[rpid]["elapsed_sec"]))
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
            except ValueError:
                continue
            try:
                util = int(float(cols[5]))
            except ValueError:
                util = 0
            is_idle = mem_used_gb < 1.0 and util < 5
            gobj: Dict[str, Any] = {
                "index": idx,
                "name": self._short_gpu_name(cols[2]),
                "mem_used_gb": mem_used_gb,
                "mem_total_gb": mem_total_gb,
                "util_pct": util,
                "state": "idle" if is_idle else "others",
                "owner_label": "",
                "owner_cwd": "",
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

        others_best_mem: Dict[int, float] = {}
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
            if not matched_run and pid > 0:
                # Trace parent-PID chain so child workers spawned by bash/torchrun/deepspeed
                # still map back to run_track.py's PID even when CUDA_VISIBLE_DEVICES is set inside a script.
                cur_p = pid
                seen_p = set()
                for _ in range(10):
                    if cur_p in seen_p or cur_p not in ps_map:
                        break
                    seen_p.add(cur_p)
                    ppid = int(ps_map[cur_p].get("ppid") or 0)
                    if ppid in active_pid_to_run:
                        matched_run = active_pid_to_run[ppid]
                        break
                    if ppid <= 1:
                        break
                    cur_p = ppid
            pid_cwd = cwd_map.get(pid, "")
            if not matched_run and remote_user and puser == remote_user:
                cand_run = active_gpu_to_run.get(gobj["index"])
                if cand_run:
                    cand_pid = str(cand_run.get("project_id") or "")
                    cand_rules = [(rp_id, rp_dir) for rp_id, rp_dir in repo_rules if rp_id == cand_pid]
                    if not cand_rules or self._match_project_by_repo(pid_cwd, full_args, cand_rules) == cand_pid:
                        matched_run = cand_run
            matched_proj = matched_run.get("project_id") if matched_run else None
            tracked = bool(matched_run)
            if not tracked:
                repo_proj = self._match_project_by_repo(pid_cwd, full_args, repo_rules)
                if repo_proj:
                    matched_proj = repo_proj
            is_mine = tracked or bool(matched_proj)

            gobj["processes"].append(
                {
                    "pid": pid,
                    "user": puser,
                    "cmd": short_cmd,
                    "cwd": pid_cwd,
                    "elapsed": elapsed,
                    "mem_gb": mem_gb,
                    "is_mine": is_mine,
                    "tracked": tracked,
                    "project_id": matched_proj,
                }
            )
            if is_mine:
                prev_tracked = bool(gobj.get("tracked"))
                gobj["state"] = "mine"
                if tracked or not prev_tracked:
                    gobj["tracked"] = tracked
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
                gidx = gobj["index"]
                if not gobj["owner_label"] or mem_gb > others_best_mem.get(gidx, -1.0):
                    others_best_mem[gidx] = mem_gb
                    gobj["owner_label"] = self._extract_others_label(
                        puser, remote_user, pid_cwd, full_args, short_cmd
                    )
                    gobj["owner_cwd"] = pid_cwd
                    gobj["owner_elapsed"] = elapsed
                    gobj["pid"] = pid if pid > 0 else None
                    gobj["command"] = full_args[:160]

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
            warn_gb = float(cfg.get("warn_gb", 100))
            danger_gb = float(cfg.get("danger_gb", 50))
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
        connect_timeout = int(self.settings.get("ssh_connect_timeout_sec", 4))
        total_timeout = int(self.settings.get("ssh_total_timeout_sec", 8))
        ssh_base, _ = self._build_ssh_base_cmd(server, connect_timeout)
        if not ssh_base:
            return {"ok": False, "error": "服务器未配置 ssh_host 或 ssh.host", "lines": []}
        n = max(10, min(300, int(lines)))
        if log_path.startswith("~/"):
            qpath = '"$HOME"/' + shlex.quote(log_path[2:])
        else:
            qpath = shlex.quote(log_path)
        remote_cmd = "if [ -f {0} ]; then tail -n {1} -- {0}; else echo '__RB_LOG_NOT_FOUND__'; fi".format(
            qpath, n
        )
        cmd = ssh_base + [remote_cmd]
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
            out_lines = proc.stdout.splitlines()
            if out_lines == ["__RB_LOG_NOT_FOUND__"]:
                return {
                    "ok": False,
                    "error": "远端日志文件不存在: {}".format(log_path),
                    "lines": [],
                }
            return {
                "ok": True,
                "log_path": log_path,
                "lines": out_lines,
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
        if (
            len(parts) >= 3
            and len(parts[0]) == 8
            and parts[0].isdigit()
            and len(parts[1]) in (4, 6)
            and parts[1].isdigit()
        ):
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

    _SYS_PATH_ROOTS = {
        "usr", "bin", "sbin", "lib", "lib64", "opt", "etc", "var",
        "run", "tmp", "proc", "sys", "dev", "snap", "boot", "nix",
    }
    _GENERIC_ROOT_SEG_RE = re.compile(
        r"^(?:data\d*|mnt|home|users?|workspaces?|work|shared?|public|"
        r"disk\d*|nvme\d*|ssd\d*|hdd\d*|storage\d*|raid\d*|nfs\d*|scratch\d*|"
        r"autodl-tmp|autodl-fs|root|projects?|local|media|srv|volumes?|opt)$",
        re.I,
    )
    _ENV_BOUNDARY_SEG_RE = re.compile(
        r"^(?:\.?venv|conda|\.?conda|miniconda\d*|anaconda\d*|mambaforge|miniforge\d*|"
        r"envs?|environments?|bin|lib\d*|site-packages|dist-packages|__pycache__)$",
        re.I,
    )
    _TRAILING_GENERIC_SEGS = {
        "src", "scripts", "script", "notebooks", "notebook", "code", "codes",
        "experiments", "experiment", "exp", "exps", "runs", "run",
        "outputs", "output", "logs", "log", "train", "training",
        "eval", "evaluation", "tests", "test", "assignments", "tools", "tool",
        "utils", "models", "checkpoints", "ckpt",
    }
    _DATA_FLAG_RE = re.compile(
        r"^--?(?:model|data|dataset|ckpt|checkpoint|resume|output|out|log|"
        r"save|cache|dir|path|f|file|config|cfg|weights|pretrained|tokenizer)\b",
        re.I,
    )

    @classmethod
    def _is_sys_path(cls, path: str) -> bool:
        p = (path or "").strip()
        if not p.startswith("/"):
            return True
        segs = [s for s in p.split("/") if s]
        if not segs:
            return True
        return segs[0].lower() in cls._SYS_PATH_ROOTS

    @classmethod
    def _extract_others_label(
        cls, puser: str, remote_user: str, cwd: str, full_args: str, short_cmd: str
    ) -> str:
        """Extract concise 'user · folder/sub' (or 'folder/sub' on shared accounts) for yellow GPUs."""
        raw_user = (puser or "").strip()
        user_known = bool(raw_user and raw_user != "?")
        rem_user = (remote_user or "").strip()

        candidates: List[str] = []
        if cwd and not cls._is_sys_path(cwd):
            candidates.append(cwd.strip())

        if full_args:
            try:
                toks = shlex.split(full_args)
            except ValueError:
                toks = full_args.split()
            if toks:
                exe = toks[0].strip()
                script_candidates: List[str] = []
                other_arg_candidates: List[str] = []
                skip_next_val = False
                for tok in toks[1:]:
                    t = tok.strip()
                    if not t:
                        continue
                    if skip_next_val:
                        skip_next_val = False
                        continue
                    if t.startswith("-"):
                        if "=" not in t and (t in ("-m", "-c", "-o", "-f") or cls._DATA_FLAG_RE.match(t)):
                            skip_next_val = True
                        continue
                    if t.startswith("/") and not cls._is_sys_path(t):
                        low_t = t.lower()
                        if low_t.endswith((".py", ".sh", ".ipynb", ".rb", ".pl", ".js", ".ts")):
                            script_candidates.append(os.path.dirname(t))
                        elif not low_t.endswith(
                            (".json", ".yaml", ".yml", ".pt", ".pth", ".bin", ".safetensors", ".ckpt", ".log", ".txt", ".csv")
                        ):
                            other_arg_candidates.append(
                                os.path.dirname(t) if "." in os.path.basename(t) else t
                            )
                candidates.extend(script_candidates)
                candidates.extend(other_arg_candidates)
                if exe.startswith("/") and not cls._is_sys_path(exe):
                    candidates.append(os.path.dirname(exe))

        display_user = raw_user
        best_segs: List[str] = []
        for cand in candidates:
            segs = [s for s in cand.split("/") if s and s != "."]
            cut_idx = len(segs)
            for idx, seg in enumerate(segs):
                if cls._ENV_BOUNDARY_SEG_RE.match(seg):
                    cut_idx = idx
                    break
            segs = segs[:cut_idx]
            while segs and cls._GENERIC_ROOT_SEG_RE.match(segs[0]):
                segs.pop(0)
            if segs and user_known:
                first_low = segs[0].lower()
                raw_low = raw_user.lower()
                if first_low == raw_low:
                    segs.pop(0)
                elif (
                    raw_user.endswith("+")
                    and len(raw_user) >= 5
                    and first_low.startswith(raw_low[:-1])
                ):
                    display_user = segs.pop(0)
            if segs and rem_user and segs[0].lower() == rem_user.lower():
                segs.pop(0)
            while len(segs) > 1 and cls._GENERIC_ROOT_SEG_RE.match(segs[0]):
                segs.pop(0)
            while len(segs) > 1 and segs[-1].lower() in cls._TRAILING_GENERIC_SEGS:
                segs.pop()
            if segs:
                best_segs = segs
                break

        same_account = bool(user_known and rem_user and display_user.lower() == rem_user.lower())
        fallback_cmd = (short_cmd or "").strip()
        if fallback_cmd == "proc":
            fallback_cmd = ""

        if user_known and not same_account:
            if best_segs:
                return "{} · {}".format(display_user, "/".join(best_segs[:2]))
            if fallback_cmd:
                return "{} · {}".format(display_user, fallback_cmd)
            return display_user

        if best_segs:
            return "/".join(best_segs[:3])
        return fallback_cmd

    @staticmethod
    def _shorten_cmd(args: str) -> str:
        s = (args or "").strip()
        if not s:
            return "proc"
        parts = s.split()
        base = os.path.basename(parts[0])
        if (base in ("python", "python3", "bash", "sh", "torchrun") or re.match(r"^python3\.\d+$", base)) and len(parts) > 1:
            for tok in parts[1:]:
                if not tok.startswith("-"):
                    base = os.path.basename(tok)
                    break
        return base[:22]

    @staticmethod
    def _format_duration(seconds: int) -> str:
        total_mins = int(max(0, int(seconds)) // 60)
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

    @classmethod
    def _normalize_duration_str(cls, raw: str) -> str:
        s = raw.strip()
        if not s:
            return ""
        m = re.match(r"^(?:(\d+)\s*d)?\s*(?:(\d+)\s*h)?\s*(?:(\d+)\s*m)?\s*(?:(\d+)\s*s)?$", s, re.I)
        if m and any(m.groups()):
            d = int(m.group(1) or 0)
            h = int(m.group(2) or 0)
            mn = int(m.group(3) or 0)
            sec = int(m.group(4) or 0)
            return cls._format_duration(d * 86400 + h * 3600 + mn * 60 + sec)
        return s

    @staticmethod
    def _build_mock_disks(
        server: Dict[str, Any], presets: Dict[str, Dict[str, Any]]
    ) -> List[Dict[str, Any]]:
        sid = server.get("id", "mock")
        disk_cfgs = [d for d in server.get("disks", []) if isinstance(d, dict) and d.get("mount")]
        has_explicit_primary = any(d.get("primary") for d in disk_cfgs)
        out: List[Dict[str, Any]] = []
        for idx, cfg in enumerate(disk_cfgs):
            mount = str(cfg.get("mount", "")).strip()
            is_primary = bool(cfg.get("primary")) if has_explicit_primary else (idx == 0)
            warn_gb = float(cfg.get("warn_gb", 100))
            danger_gb = float(cfg.get("danger_gb", 50))
            if mount in presets:
                p = presets[mount]
                avail_gb = float(p["avail_gb"])
                total_gb = float(p["total_gb"])
                used_pct = str(p["used_pct"])
            else:
                low = mount.lower()
                if (
                    not (mount.startswith("/") or mount == "~" or mount.startswith("~/"))
                    or "invalid" in low
                    or "notfound" in low
                ):
                    out.append(
                        {
                            "mount": mount,
                            "primary": is_primary,
                            "avail_gb": None,
                            "total_gb": None,
                            "used_pct": "N/A",
                            "level": "unknown",
                            "warn_gb": warn_gb,
                            "danger_gb": danger_gb,
                        }
                    )
                    continue
                hv = int(hashlib.md5("{}:{}".format(sid, mount).encode("utf-8")).hexdigest()[:6], 16)
                total_gb = 1000.0
                avail_gb = round(95.0 + (hv % 7600) / 10.0, 1)
                used_pct = "{}%".format(max(1, min(99, int(round((total_gb - avail_gb) * 100.0 / total_gb)))))
            level = "ok"
            if avail_gb <= danger_gb:
                level = "danger"
            elif avail_gb <= warn_gb:
                level = "warn"
            out.append(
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
        return out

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
                        "owner_label": "alice · llm-infer",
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
                        "owner_label": "alice · bench-probe",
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
                "disks": self._build_mock_disks(
                    server,
                    {
                        "/data": {"avail_gb": 50.0, "total_gb": 1800.0, "used_pct": "97%"},
                        "/home": {"avail_gb": 0.0, "total_gb": 100.0, "used_pct": "100%"},
                    },
                ),
                "tmux": [
                    {"name": "bp_s1_drv", "windows": 2, "uptime": "2h14m", "attached": False, "attach_cmd": "tmux a -t bp_s1_drv"},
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
                            "run_id": "20261209_1042_s1_bs4_oom",
                            "exp_label": "s1_bs4_oom",
                            "project_id": "sdft-paper",
                            "status": "failed",
                            "exit_code": 1,
                            "started_at": "2026-12-09 10:42:00",
                            "finished_at": "2026-12-09 10:53:44",
                            "duration": "11m",
                            "server": sid,
                            "ssh_host": "mock-gpu-3090",
                            "gpus": "0",
                            "pid": 41008,
                            "tmux_session": "bp_s1_bs4",
                            "command": "bash run_s1.sh --split dev40 --micro_bs 4 --lr 2e-5",
                            "error_summary": "CUDA out of memory: Tried to allocate 1.84 GiB (GPU 0; 23.69 GiB total)",
                            "log_path": "/data/YOUR_NAME/research_board/sdft-paper/logs/20261209_1042_s1_bs4_oom.log",
                        },
                        {
                            "run_id": "20261209_0115_s1_input_only",
                            "exp_label": "s1_input_only",
                            "project_id": "sdft-paper",
                            "status": "done",
                            "exit_code": 0,
                            "started_at": "2026-12-09 01:15:00",
                            "finished_at": "2026-12-09 02:13:20",
                            "duration": "58m",
                            "server": sid,
                            "ssh_host": "mock-gpu-3090",
                            "gpus": "2",
                            "pid": 51204,
                            "tmux_session": "bp_s1_in",
                            "git_commit": "a1b2c3d",
                            "git_dirty": False,
                            "command": "bash run_s1.sh --split dev40 --input_mode article_only --seed 42",
                            "log_path": "/data/YOUR_NAME/research_board/sdft-paper/logs/20261209_0115_s1_input_only.log",
                        },
                        {
                            "run_id": "20261209_0320_s1_kl05_ablation",
                            "exp_label": "s1_kl05_ablation",
                            "project_id": "sdft-paper",
                            "status": "done",
                            "exit_code": 0,
                            "started_at": "2026-12-09 03:20:00",
                            "finished_at": "2026-12-09 04:32:10",
                            "duration": "1h12m",
                            "server": sid,
                            "ssh_host": "mock-gpu-3090",
                            "gpus": "3",
                            "pid": 52890,
                            "tmux_session": "bp_s1_kl05",
                            "git_commit": "a1b2c3d",
                            "git_dirty": False,
                            "command": "bash run_s1.sh --split dev40 --kl 0.5 --seed 42",
                            "log_path": "/data/YOUR_NAME/research_board/sdft-paper/logs/20261209_0320_s1_kl05_ablation.log",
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
                {
                    "index": 0,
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
                    "owner_label": "bob · vllm-server",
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
            "disks": self._build_mock_disks(
                server,
                {
                    "/data": {"avail_gb": 642.5, "total_gb": 4000.0, "used_pct": "84%"},
                    "/home": {"avail_gb": 38.2, "total_gb": 100.0, "used_pct": "62%"},
                },
            ),
            "tmux": [
                {"name": "s1_kl01", "windows": 1, "uptime": "52m", "attached": False, "attach_cmd": "tmux a -t s1_kl01"},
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
                    },
                    {
                        "run_id": "20261209_0815_s1_kl02_full",
                        "exp_label": "s1_kl02_full",
                        "project_id": "sdft-paper",
                        "run_type": "formal",
                        "status": "done",
                        "live_status": "done",
                        "exit_code": 0,
                        "started_at": "2026-12-09 08:15:00",
                        "finished_at": "2026-12-09 09:42:18",
                        "duration": "1h27m",
                        "server": sid,
                        "ssh_host": "mock-gpu-a800",
                        "gpus": "2",
                        "pid": 19842,
                        "tmux_session": "s1_kl02",
                        "git_commit": "a1b2c3d",
                        "git_dirty": False,
                        "command": "bash run_s1.sh --split dev40 --kl 0.2 --seed 42 --max_tokens 512",
                        "log_path": "/data/YOUR_NAME/research_board/sdft-paper/logs/20261209_0815_s1_kl02_full.log",
                    },
                ],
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
