#!/usr/bin/env python3
"""Research Board V2 local web server (100% Python 3.8+ stdlib, zero polling).

- Strictly bound to 127.0.0.1:<port>
- ETag / 304 Not Modified via os.stat() fingerprint (<0.2ms when unchanged)
- V2 ultra-lean per-project data: project.json + timeline.jsonl + optional records.json
- Atomic locked endpoints for To-Do List (data/todos.json) & sidebar project management
- On-demand concurrent remote SSH probe + whitelisted log tail viewer
"""
from __future__ import annotations

import contextlib
import collections
import fcntl
import glob
import hashlib
import json
import os
import re
import threading
import urllib.parse
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Dict, Iterator, List, Optional, Set, Tuple

from remote_probe import RemoteProbeManager

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
APP_VERSION = "0.7.13"
MAX_POST_BYTES = 2 * 1024 * 1024


def _read_json_safe(path: str, default: Any) -> Tuple[Any, Optional[str]]:
    if not os.path.isfile(path):
        return default, None
    try:
        with open(path, "r", encoding="utf-8") as fh:
            return json.load(fh), None
    except json.JSONDecodeError as exc:
        return default, "JSON 语法错误（第 {} 行第 {} 列）: {}".format(
            exc.lineno, exc.colno, exc.msg
        )
    except Exception as exc:
        return default, "读取失败: {}".format(exc)


def _read_jsonl_safe(path: str) -> Tuple[List[Dict[str, Any]], Optional[str]]:
    if not os.path.isfile(path):
        return [], None
    items: List[Dict[str, Any]] = []
    bad_lines: List[str] = []
    try:
        with open(path, "r", encoding="utf-8") as fh:
            for lineno, line in enumerate(fh, 1):
                s = line.strip()
                if not s:
                    continue
                try:
                    obj = json.loads(s)
                    if isinstance(obj, dict):
                        items.append(obj)
                except json.JSONDecodeError as exc:
                    bad_lines.append("第 {} 行: {}".format(lineno, exc.msg))
    except Exception as exc:
        return [], "读取失败: {}".format(exc)
    err = "部分行解析失败（已跳过）: " + "; ".join(bad_lines[:3]) if bad_lines else None
    return items, err


def _atomic_write_json(path: str, obj: Any, mode: Optional[int] = None) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = "{}.tmp.{}.{}".format(path, os.getpid(), threading.get_ident())
    if mode is not None:
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, mode)
        try:
            os.chmod(tmp, mode)
        except OSError:
            pass
        fh = os.fdopen(fd, "w", encoding="utf-8")
    else:
        fh = open(tmp, "w", encoding="utf-8")
    with fh:
        json.dump(obj, fh, ensure_ascii=False, indent=2)
        fh.write("\n")
    os.replace(tmp, path)


def _atomic_write_jsonl(path: str, items: List[Dict[str, Any]]) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = "{}.tmp.{}.{}".format(path, os.getpid(), threading.get_ident())
    with open(tmp, "w", encoding="utf-8") as fh:
        for obj in items:
            fh.write(json.dumps(obj, ensure_ascii=False) + "\n")
    os.replace(tmp, path)


@contextlib.contextmanager
def _file_lock(lock_path: str) -> Iterator[None]:
    os.makedirs(os.path.dirname(lock_path), exist_ok=True)
    fh = open(lock_path, "a+", encoding="utf-8")
    try:
        fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
        yield
    finally:
        try:
            fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
        finally:
            fh.close()


class BoardContext:
    """Holds config resolution, local V2 payloads, todos, and remote probe manager."""

    def __init__(self, base_dir: str) -> None:
        self.base_dir = base_dir
        self.settings, _ = _read_json_safe(
            os.path.join(base_dir, "config", "settings.json"), {}
        )
        self.probe_mgr = RemoteProbeManager(base_dir, self.settings)

    def data_root(self, settings: Optional[Dict[str, Any]] = None) -> str:
        s = settings if settings is not None else self.settings
        root = s.get("data_dir", "data")
        return root if os.path.isabs(root) else os.path.join(self.base_dir, root)

    def todos_path(self) -> str:
        return os.path.join(self.data_root(), "todos.json")

    def projects_cfg_path(self) -> str:
        return os.path.join(self.base_dir, "config", "projects.json")

    def servers_cfg_path(self) -> str:
        return os.path.join(self.base_dir, "config", "servers.json")

    def servers_secrets_path(self) -> str:
        return os.path.join(self.base_dir, "config", ".servers.secrets.json")

    def load_configs(self) -> Tuple[Dict[str, Any], List[Dict[str, Any]], List[Dict[str, Any]], Dict[str, str]]:
        errors: Dict[str, str] = {}
        settings, e1 = _read_json_safe(os.path.join(self.base_dir, "config", "settings.json"), {})
        if e1:
            errors["config/settings.json"] = e1
        servers_doc, e2 = _read_json_safe(self.servers_cfg_path(), {"servers": []})
        if e2:
            errors["config/servers.json"] = e2
        projects_doc, e3 = _read_json_safe(self.projects_cfg_path(), {"projects": []})
        if e3:
            errors["config/projects.json"] = e3
        servers_list: List[Dict[str, Any]] = servers_doc.get("servers", [])
        # Merge local-only gitignored secrets (e.g. password for password-auth SSH) in memory on 127.0.0.1
        secrets_doc, _ = _read_json_safe(self.servers_secrets_path(), {})
        if isinstance(secrets_doc, dict) and secrets_doc:
            for srv in servers_list:
                if not isinstance(srv, dict):
                    continue
                sec = secrets_doc.get(srv.get("id"))
                if isinstance(sec, dict) and sec:
                    ssh_obj = dict(srv.get("ssh")) if isinstance(srv.get("ssh"), dict) else {}
                    for k, v in sec.items():
                        if v is not None and str(v) != "":
                            ssh_obj[k] = v
                    srv["ssh"] = ssh_obj
        self.settings = settings or self.settings
        self.probe_mgr.settings = self.settings
        return (
            self.settings,
            servers_list,
            projects_doc.get("projects", []),
            errors,
        )

    def resolve_project_dir(self, settings: Dict[str, Any], proj: Dict[str, Any]) -> str:
        if proj.get("board_dir"):
            return os.path.expanduser(proj["board_dir"])
        return os.path.join(self.data_root(settings), proj["id"])

    @staticmethod
    def _stat_sig(path: str) -> str:
        try:
            st = os.stat(path)
            return "{}:{}:{}".format(
                path, getattr(st, "st_mtime_ns", int(st.st_mtime * 1e9)), st.st_size
            )
        except OSError:
            return "{}:missing".format(path)

    def compute_local_etag(self) -> str:
        parts: List[str] = [
            "v:" + APP_VERSION,
            self._stat_sig(os.path.join(self.base_dir, "config", "settings.json")),
            self._stat_sig(self.servers_cfg_path()),
            self._stat_sig(self.servers_secrets_path()),
            self._stat_sig(self.projects_cfg_path()),
            self._stat_sig(self.todos_path()),
        ]
        settings, _, projects, _ = self.load_configs()
        for proj in projects:
            pdir = self.resolve_project_dir(settings, proj)
            for fname in ("project.json", "records.json", "timeline.jsonl"):
                parts.append(self._stat_sig(os.path.join(pdir, fname)))
            arch_dir = os.path.join(pdir, "archive")
            if os.path.isdir(arch_dir):
                for af in sorted(os.listdir(arch_dir)):
                    parts.append(self._stat_sig(os.path.join(arch_dir, af)))
        digest = hashlib.md5("|".join(parts).encode("utf-8")).hexdigest()[:16]
        return '"{}"'.format(digest)

    def build_local_payload(self) -> Dict[str, Any]:
        settings, servers, projects, cfg_errors = self.load_configs()
        data_by_project: Dict[str, Dict[str, Any]] = {}

        for proj in projects:
            pid = proj["id"]
            pdir = self.resolve_project_dir(settings, proj)
            file_errors: Dict[str, str] = {}

            pdoc, err = _read_json_safe(os.path.join(pdir, "project.json"), {})
            if err:
                file_errors["project.json"] = err
            if not isinstance(pdoc, dict):
                pdoc = {}

            rec_path = os.path.join(pdir, "records.json")
            has_records_file = os.path.isfile(rec_path)
            rdoc, err = _read_json_safe(rec_path, None) if has_records_file else (None, None)
            if err:
                file_errors["records.json"] = err

            tl_items, err = _read_jsonl_safe(os.path.join(pdir, "timeline.jsonl"))
            if err:
                file_errors["timeline.jsonl"] = err

            arch_dir = os.path.join(pdir, "archive")
            tl_arch_files = glob.glob(os.path.join(arch_dir, "timeline-*.jsonl"))
            arch_tl_count = 0
            for afp in tl_arch_files:
                try:
                    with open(afp, "r", encoding="utf-8") as afh:
                        arch_tl_count += sum(1 for ln in afh if ln.strip())
                except OSError:
                    pass
            dec_arch_path = os.path.join(arch_dir, "decisions-archived.json")
            arch_dec_count = 0
            if os.path.isfile(dec_arch_path):
                adoc, _ = _read_json_safe(dec_arch_path, {"decisions": []})
                if isinstance(adoc, dict) and isinstance(adoc.get("decisions"), list):
                    arch_dec_count = len(adoc["decisions"])
            has_timeline_archive = arch_tl_count > 0
            has_decision_archive = arch_dec_count > 0

            data_by_project[pid] = {
                "project_dir": pdir,
                "project": {
                    "title": pdoc.get("title") or proj.get("name") or pid,
                    "goal": pdoc.get("goal", ""),
                    "stage": pdoc.get("stage", ""),
                    "local_repo": pdoc.get("local_repo", ""),
                    "remote_repo": pdoc.get("remote_repo", ""),
                    "env": pdoc.get("env", ""),
                    "data_paths": pdoc.get("data_paths", ""),
                    "docs": pdoc.get("docs", ""),
                    "updated_at": pdoc.get("updated_at", ""),
                    "decisions": pdoc.get("decisions", []) if isinstance(pdoc.get("decisions"), list) else [],
                    "roadmap": pdoc.get("roadmap", []) if isinstance(pdoc.get("roadmap"), list) else [],
                },
                "records": rdoc if isinstance(rdoc, dict) else None,
                "timeline": tl_items,
                "has_timeline_archive": has_timeline_archive,
                "archived_timeline_count": arch_tl_count,
                "has_decision_archive": has_decision_archive,
                "archived_decision_count": arch_dec_count,
                "file_errors": file_errors,
            }

        todos_doc, todos_err = _read_json_safe(self.todos_path(), {"items": []})
        if todos_err:
            cfg_errors["data/todos.json"] = todos_err
        todos_items = todos_doc.get("items", []) if isinstance(todos_doc, dict) else []

        return {
            "settings": {
                "port": settings.get("port", 9999),
                "remote_cooldown_sec": settings.get("remote_cooldown_sec", 30),
                "board_root": self.base_dir,
                "guide_path": os.path.join(self.base_dir, "AGENT_GUIDE.md"),
            },
            "servers": servers,
            "projects": projects,
            "data_by_project": data_by_project,
            "todos": todos_items,
            "config_errors": cfg_errors,
            "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        }

    # ------------------------------------------------------------------
    # To-Do List persistence (isolated data/todos.json)
    # ------------------------------------------------------------------
    def get_todos(self) -> Dict[str, Any]:
        doc, err = _read_json_safe(self.todos_path(), {"items": []})
        items = doc.get("items", []) if isinstance(doc, dict) else []
        return {"ok": err is None, "error": err, "items": items}

    def save_todos(self, items: List[Dict[str, Any]]) -> Dict[str, Any]:
        cleaned: List[Dict[str, Any]] = []
        now_iso = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        base_ms = int(datetime.now().timestamp() * 1000)
        seen_ids: Set[str] = set()
        for idx, raw in enumerate(items):
            if not isinstance(raw, dict):
                continue
            title = str(raw.get("title", "")).strip()
            if not title:
                continue
            due = raw.get("due")
            due_str = str(due).strip() if due else None
            if due_str and len(due_str) != 10:
                due_str = None
            tid = str(raw.get("id") or "td-{}-{}".format(base_ms, idx))
            while tid in seen_ids:
                tid = "{}-{}".format(tid, idx)
            seen_ids.add(tid)
            cleaned.append(
                {
                    "id": tid,
                    "title": title[:240],
                    "due": due_str,
                    "important": bool(raw.get("important", False)),
                    "done": bool(raw.get("done", False)),
                    "note": str(raw.get("note", "") or "")[:600],
                    "created_at": str(raw.get("created_at") or now_iso),
                    "done_at": str(raw.get("done_at")) if raw.get("done") and raw.get("done_at") else (now_iso if raw.get("done") else None),
                }
            )
        tpath = self.todos_path()
        lock_path = os.path.join(os.path.dirname(tpath), ".todos.lock")
        with _file_lock(lock_path):
            _atomic_write_json(tpath, {"items": cleaned, "updated_at": now_iso})
        return {"ok": True, "items": cleaned}

    # ------------------------------------------------------------------
    # Sidebar project management (config/projects.json + sync title)
    # ------------------------------------------------------------------
    def manage_project(self, body: Dict[str, Any]) -> Tuple[int, Dict[str, Any]]:
        action = str(body.get("action", "")).strip()
        pid = str(body.get("id", "")).strip()
        if not pid or action not in ("move", "archive", "rename"):
            return 400, {"ok": False, "error": "无效的项目管理参数"}

        cfg_path = self.projects_cfg_path()
        lock_path = os.path.join(os.path.dirname(cfg_path), ".projects.lock")
        with _file_lock(lock_path):
            doc, err = _read_json_safe(cfg_path, {"projects": []})
            if err or not isinstance(doc, dict):
                return 500, {"ok": False, "error": err or "projects.json 格式异常"}
            projects: List[Dict[str, Any]] = doc.get("projects", [])
            idx = next((i for i, p in enumerate(projects) if p.get("id") == pid), -1)
            if idx < 0:
                return 404, {"ok": False, "error": "未找到项目: {}".format(pid)}

            if action == "archive":
                projects[idx]["archived"] = bool(body.get("archived", True))
                _atomic_write_json(cfg_path, doc)
                return 200, {"ok": True, "projects": projects}

            if action == "move":
                direction = str(body.get("direction", "")).strip()
                is_arch = bool(projects[idx].get("archived", False))
                same_group = [i for i, p in enumerate(projects) if bool(p.get("archived", False)) == is_arch]
                pos = same_group.index(idx)
                if direction == "top" and pos > 0:
                    moved = projects.pop(idx)
                    projects.insert(same_group[0], moved)
                elif direction == "up" and pos > 0:
                    swap_i = same_group[pos - 1]
                    projects[idx], projects[swap_i] = projects[swap_i], projects[idx]
                elif direction == "down" and pos < len(same_group) - 1:
                    swap_i = same_group[pos + 1]
                    projects[idx], projects[swap_i] = projects[swap_i], projects[idx]
                _atomic_write_json(cfg_path, doc)
                return 200, {"ok": True, "projects": projects}

            if action == "rename":
                new_name = str(body.get("name", "")).strip()
                if not new_name:
                    return 400, {"ok": False, "error": "项目名称不能为空"}
                projects[idx]["name"] = new_name[:80]
                _atomic_write_json(cfg_path, doc)

                # Safely sync display title inside data/<id>/project.json without touching id or folders
                settings, _, _, _ = self.load_configs()
                pdir = self.resolve_project_dir(settings, projects[idx])
                pjson_path = os.path.join(pdir, "project.json")
                if os.path.isfile(pjson_path):
                    with _file_lock(os.path.join(pdir, ".board.lock")):
                        pdoc, perr = _read_json_safe(pjson_path, {})
                        if not perr and isinstance(pdoc, dict):
                            pdoc["title"] = new_name[:80]
                            _atomic_write_json(pjson_path, pdoc)
                return 200, {"ok": True, "projects": projects}

        return 400, {"ok": False, "error": "未处理操作"}

    def update_server_disks(self, body: Dict[str, Any]) -> Tuple[int, Dict[str, Any]]:
        """Atomically update monitored disk paths for a server in config/servers.json."""
        sid = str(body.get("server_id", "")).strip()
        raw_paths = body.get("paths")
        if not sid or not isinstance(raw_paths, list):
            return 400, {"ok": False, "error": "无效的磁盘路径参数"}

        cleaned_paths: List[str] = []
        seen = set()
        for item in raw_paths:
            p = str(item or "").strip()
            if not p:
                continue
            if len(p) > 240 or any(ch in p for ch in ("\n", "\r", "\x00")):
                return 400, {"ok": False, "error": "路径包含非法字符或过长"}
            if not (p.startswith("/") or p == "~" or p.startswith("~/")):
                return 400, {"ok": False, "error": "路径需以 / 或 ~ 开头（如 /data、/home、~/work）"}
            if len(p) > 1 and p.endswith("/"):
                p = p.rstrip("/") or "/"
            if p not in seen:
                seen.add(p)
                cleaned_paths.append(p)
            if len(cleaned_paths) > 8:
                return 400, {"ok": False, "error": "单台服务器最多配置 8 个监控路径"}

        cfg_path = self.servers_cfg_path()
        lock_path = os.path.join(os.path.dirname(cfg_path), ".servers.lock")
        with _file_lock(lock_path):
            doc, err = _read_json_safe(cfg_path, {"servers": []})
            if err or not isinstance(doc, dict):
                return 500, {"ok": False, "error": err or "servers.json 格式异常"}
            servers: List[Dict[str, Any]] = doc.get("servers", [])
            srv = next((s for s in servers if s.get("id") == sid), None)
            if not srv:
                return 404, {"ok": False, "error": "未找到服务器: {}".format(sid)}

            old_map = {
                str(d.get("mount", "")).strip(): d
                for d in srv.get("disks", [])
                if isinstance(d, dict) and d.get("mount")
            }
            new_disks: List[Dict[str, Any]] = []
            for idx, m in enumerate(cleaned_paths):
                prev = old_map.get(m, {})
                entry: Dict[str, Any] = {"mount": m}
                if idx == 0:
                    entry["primary"] = True
                entry["warn_gb"] = prev.get("warn_gb", 100)
                entry["danger_gb"] = prev.get("danger_gb", 50)
                new_disks.append(entry)

            srv["disks"] = new_disks
            _atomic_write_json(cfg_path, doc)
        _, merged_servers, _, _ = self.load_configs()
        return 200, {"ok": True, "server_id": sid, "disks": new_disks, "servers": merged_servers}

    def save_server(self, body: Dict[str, Any]) -> Tuple[int, Dict[str, Any]]:
        """Atomically create or update a server in config/servers.json (+ gitignored local secret for password auth)."""
        orig_id = str(body.get("orig_id") or "").strip()
        req_id = str(body.get("id") or "").strip()
        name = str(body.get("name") or "").strip()
        ssh_host = str(body.get("ssh_host") or "").strip()
        host = str(body.get("host") or "").strip()
        user = str(body.get("user") or "").strip()
        port_raw = str(body.get("port") if body.get("port") is not None else "").strip()
        auth = str(body.get("auth") or "key").strip().lower()
        if auth not in ("key", "password"):
            auth = "key"
        key_path = str(body.get("key_path") or "").strip()
        password = str(body.get("password") or "")
        proxy_jump = str(body.get("proxy_jump") or "").strip()
        rdir = str(body.get("remote_board_dir") or "").strip()

        if not name:
            return 400, {"ok": False, "error": "请填写服务器名称（如 RTX 3090 / A800）"}
        if not ssh_host and not host:
            return 400, {"ok": False, "error": "请填写 IP/Host 或 SSH Alias"}
        if host and not user:
            return 400, {"ok": False, "error": "请填写 SSH 用户名"}
        for val_label, val_txt in (
            ("名称", name),
            ("IP/Host", host),
            ("用户名", user),
            ("SSH Alias", ssh_host),
            ("私钥路径", key_path),
            ("跳板机", proxy_jump),
            ("远端看板目录", rdir),
        ):
            if any(ch in val_txt for ch in ("\n", "\r", "\x00")):
                return 400, {"ok": False, "error": "{}包含非法字符".format(val_label)}
        for val_label, val_txt in (
            ("IP/Host", host),
            ("用户名", user),
            ("SSH Alias", ssh_host),
            ("跳板机", proxy_jump),
        ):
            if val_txt.startswith("-"):
                return 400, {"ok": False, "error": "{}不能以 '-' 开头".format(val_label)}

        port_num: Optional[int] = None
        if port_raw:
            if not port_raw.isdigit() or not (1 <= int(port_raw) <= 65535):
                return 400, {"ok": False, "error": "端口须为 1–65535 的整数"}
            port_num = int(port_raw)

        raw_disks = body.get("disks")
        parsed_disks: Optional[List[str]] = None
        if raw_disks is not None:
            items = raw_disks if isinstance(raw_disks, list) else re.split(r"[,，;；\s]+", str(raw_disks))
            cleaned: List[str] = []
            seen_d: Set[str] = set()
            for item in items:
                p = str(item or "").strip()
                if not p:
                    continue
                if len(p) > 240 or any(ch in p for ch in ("\n", "\r", "\x00")):
                    return 400, {"ok": False, "error": "磁盘路径包含非法字符或过长"}
                if not (p.startswith("/") or p == "~" or p.startswith("~/")):
                    return 400, {"ok": False, "error": "磁盘路径需以 / 或 ~ 开头（如 /data、/home）"}
                if len(p) > 1 and p.endswith("/"):
                    p = p.rstrip("/") or "/"
                if p not in seen_d:
                    seen_d.add(p)
                    cleaned.append(p)
                if len(cleaned) > 8:
                    return 400, {"ok": False, "error": "单台服务器最多配置 8 个监控路径"}
            parsed_disks = cleaned

        cfg_path = self.servers_cfg_path()
        sec_path = self.servers_secrets_path()
        lock_path = os.path.join(os.path.dirname(cfg_path), ".servers.lock")
        created = False
        with _file_lock(lock_path):
            doc, err = _read_json_safe(cfg_path, {"servers": []})
            if err or not isinstance(doc, dict):
                return 500, {"ok": False, "error": err or "servers.json 格式异常"}
            servers: List[Dict[str, Any]] = doc.setdefault("servers", [])

            target_idx = -1
            if orig_id:
                target_idx = next((i for i, s in enumerate(servers) if s.get("id") == orig_id), -1)
                if target_idx < 0:
                    return 404, {"ok": False, "error": "未找到服务器: {}".format(orig_id)}
                sid = orig_id
                srv = servers[target_idx]
            else:
                existing_ids = {str(s.get("id") or "") for s in servers}
                if req_id:
                    if not re.match(r"^[A-Za-z0-9_-]{1,40}$", req_id):
                        return 400, {"ok": False, "error": "服务器 ID 仅支持英文、数字、- 和 _"}
                    if req_id in existing_ids:
                        return 400, {"ok": False, "error": "服务器 ID 已存在: {}".format(req_id)}
                    sid = req_id
                else:
                    slug = re.sub(r"[^a-z0-9]+", "-", (name or host or ssh_host).lower()).strip("-")[:24]
                    base_id = (slug if slug.startswith("gpu-") else ("gpu-" + slug)) if slug else "gpu-srv"
                    sid = base_id
                    seq = 2
                    while sid in existing_ids:
                        sid = "{}-{}".format(base_id, seq)
                        seq += 1
                srv = {"id": sid}
                servers.append(srv)
                created = True

            srv["name"] = name
            if rdir:
                srv["remote_board_dir"] = rdir
            else:
                srv.pop("remote_board_dir", None)
            if ssh_host:
                srv["ssh_host"] = ssh_host
            else:
                srv.pop("ssh_host", None)

            # Real credentials entered in UI replace any mock demo flag
            srv.pop("mock", None)
            srv.pop("mock_offline", None)
            srv.pop("mock_offline_reason", None)

            prev_ssh = srv.get("ssh") if isinstance(srv.get("ssh"), dict) else {}
            if host or user or auth or key_path or proxy_jump:
                ssh_obj: Dict[str, Any] = {}
                if host:
                    ssh_obj["host"] = host
                if port_num is not None:
                    ssh_obj["port"] = port_num
                if user:
                    ssh_obj["user"] = user
                ssh_obj["auth"] = auth
                if auth == "key" and key_path:
                    ssh_obj["key_path"] = key_path
                if auth == "password" and prev_ssh.get("password_hint"):
                    ssh_obj["password_hint"] = prev_ssh["password_hint"]
                if prev_ssh.get("work_dir"):
                    ssh_obj["work_dir"] = prev_ssh["work_dir"]
                if proxy_jump:
                    ssh_obj["proxy_jump"] = proxy_jump
                srv["ssh"] = ssh_obj
            else:
                srv.pop("ssh", None)

            if parsed_disks is not None or created:
                disk_list = parsed_disks if parsed_disks is not None else []
                old_map = {
                    str(d.get("mount", "")).strip(): d
                    for d in srv.get("disks", [])
                    if isinstance(d, dict) and d.get("mount")
                }
                new_disks: List[Dict[str, Any]] = []
                for idx_d, m in enumerate(disk_list):
                    prev = old_map.get(m, {})
                    entry: Dict[str, Any] = {"mount": m}
                    if idx_d == 0:
                        entry["primary"] = True
                    entry["warn_gb"] = prev.get("warn_gb", 100)
                    entry["danger_gb"] = prev.get("danger_gb", 50)
                    new_disks.append(entry)
                srv["disks"] = new_disks

            _atomic_write_json(cfg_path, doc)

            # Maintain local-only gitignored password secrets safely (chmod 600)
            if auth == "password" and password:
                sec_doc, _ = _read_json_safe(sec_path, {})
                if not isinstance(sec_doc, dict):
                    sec_doc = {}
                sec_entry = sec_doc.get(sid) if isinstance(sec_doc.get(sid), dict) else {}
                sec_entry["password"] = password
                sec_doc[sid] = sec_entry
                _atomic_write_json(sec_path, sec_doc, mode=0o600)
            elif auth == "key" and os.path.isfile(sec_path):
                sec_doc, _ = _read_json_safe(sec_path, {})
                if isinstance(sec_doc, dict) and sid in sec_doc:
                    sec_doc.pop(sid, None)
                    _atomic_write_json(sec_path, sec_doc, mode=0o600)

        self.probe_mgr.evict_server_cache(sid, remove_disk=False)
        _, merged_servers, _, _ = self.load_configs()
        return 200, {"ok": True, "server_id": sid, "created": created, "servers": merged_servers}

    def delete_server(self, body: Dict[str, Any]) -> Tuple[int, Dict[str, Any]]:
        """Atomically delete a server, its local secret/cache, and any project references."""
        sid = str(body.get("server_id") or "").strip()
        if not sid:
            return 400, {"ok": False, "error": "缺少 server_id"}

        cfg_path = self.servers_cfg_path()
        sec_path = self.servers_secrets_path()
        srv_lock = os.path.join(os.path.dirname(cfg_path), ".servers.lock")
        with _file_lock(srv_lock):
            doc, err = _read_json_safe(cfg_path, {"servers": []})
            if err or not isinstance(doc, dict):
                return 500, {"ok": False, "error": err or "servers.json 格式异常"}
            servers: List[Dict[str, Any]] = doc.get("servers", [])
            next_servers = [s for s in servers if s.get("id") != sid]
            if len(next_servers) == len(servers):
                return 404, {"ok": False, "error": "未找到服务器: {}".format(sid)}
            doc["servers"] = next_servers
            _atomic_write_json(cfg_path, doc)

            if os.path.isfile(sec_path):
                sec_doc, _ = _read_json_safe(sec_path, {})
                if isinstance(sec_doc, dict) and sid in sec_doc:
                    sec_doc.pop(sid, None)
                    _atomic_write_json(sec_path, sec_doc, mode=0o600)

        # Clean up references in config/projects.json
        pcfg_path = self.projects_cfg_path()
        proj_lock = os.path.join(os.path.dirname(pcfg_path), ".projects.lock")
        with _file_lock(proj_lock):
            pdoc, perr = _read_json_safe(pcfg_path, {"projects": []})
            if not perr and isinstance(pdoc, dict):
                changed = False
                for p in pdoc.get("projects", []):
                    if isinstance(p, dict) and isinstance(p.get("servers"), list) and sid in p["servers"]:
                        p["servers"] = [x for x in p["servers"] if x != sid]
                        changed = True
                if changed:
                    _atomic_write_json(pcfg_path, pdoc)

        self.probe_mgr.evict_server_cache(sid, remove_disk=True)
        _, merged_servers, projects, _ = self.load_configs()
        return 200, {"ok": True, "server_id": sid, "servers": merged_servers, "projects": projects}

    def update_project_servers(self, body: Dict[str, Any]) -> Tuple[int, Dict[str, Any]]:
        """Atomically update a project's bound servers list in config/projects.json."""
        pid = str(body.get("project_id") or "").strip()
        raw_srvs = body.get("servers")
        if not pid or not isinstance(raw_srvs, list):
            return 400, {"ok": False, "error": "无效的关联服务器参数"}

        _, all_servers, _, _ = self.load_configs()
        valid_ids = {str(s.get("id") or "") for s in all_servers if isinstance(s, dict)}
        cleaned: List[str] = []
        seen: Set[str] = set()
        for item in raw_srvs:
            sid = str(item or "").strip()
            if sid and sid in valid_ids and sid not in seen:
                seen.add(sid)
                cleaned.append(sid)

        pcfg_path = self.projects_cfg_path()
        proj_lock = os.path.join(os.path.dirname(pcfg_path), ".projects.lock")
        with _file_lock(proj_lock):
            pdoc, perr = _read_json_safe(pcfg_path, {"projects": []})
            if perr or not isinstance(pdoc, dict):
                return 500, {"ok": False, "error": perr or "projects.json 格式异常"}
            projects: List[Dict[str, Any]] = pdoc.get("projects", [])
            proj = next((p for p in projects if p.get("id") == pid), None)
            if not proj:
                return 404, {"ok": False, "error": "未找到项目: {}".format(pid)}
            proj["servers"] = cleaned
            _atomic_write_json(pcfg_path, pdoc)

        return 200, {"ok": True, "project_id": pid, "servers": cleaned, "projects": projects}

    def toggle_roadmap_step(self, body: Dict[str, Any]) -> Tuple[int, Dict[str, Any]]:
        """Atomically toggle a roadmap step status in data/<pid>/project.json."""
        pid = str(body.get("project_id", "")).strip()
        try:
            sidx = int(body.get("stage_index"))
            stidx = int(body.get("step_index"))
        except (TypeError, ValueError):
            return 400, {"ok": False, "error": "无效的阶段或步骤索引"}
        done = bool(body.get("done", False))

        settings, _, projects, _ = self.load_configs()
        proj = next((p for p in projects if p.get("id") == pid), None)
        if not proj:
            return 404, {"ok": False, "error": "未找到项目: {}".format(pid)}

        pdir = self.resolve_project_dir(settings, proj)
        pjson = os.path.join(pdir, "project.json")
        if not os.path.isfile(pjson):
            return 404, {"ok": False, "error": "project.json 不存在"}

        with _file_lock(os.path.join(pdir, ".board.lock")):
            pdoc, err = _read_json_safe(pjson, {})
            if err or not isinstance(pdoc, dict):
                return 500, {"ok": False, "error": err or "project.json 格式异常"}
            stages = pdoc.get("roadmap", [])
            if not isinstance(stages, list) or sidx < 0 or sidx >= len(stages):
                return 400, {"ok": False, "error": "stage_index 越界"}
            steps = stages[sidx].get("steps", [])
            if not isinstance(steps, list) or stidx < 0 or stidx >= len(steps):
                return 400, {"ok": False, "error": "step_index 越界"}
            if done:
                steps[stidx]["status"] = "done"
            else:
                steps[stidx]["status"] = "active" if stages[sidx].get("status") == "active" else "todo"
            pdoc["updated_at"] = datetime.now().strftime("%Y-%m-%d %H:%M")
            _atomic_write_json(pjson, pdoc)
            return 200, {"ok": True, "status": steps[stidx]["status"], "updated_at": pdoc["updated_at"]}

    def update_decision_status(self, body: Dict[str, Any]) -> Tuple[int, Dict[str, Any]]:
        """Atomically resolve or reopen a decision in data/<pid>/project.json (or archive)."""
        pid = str(body.get("project_id", "")).strip()
        did = str(body.get("decision_id", "")).strip()
        action = str(body.get("action", "")).strip()
        if not pid or not did or action not in ("resolve", "reopen"):
            return 400, {"ok": False, "error": "无效的决策操作参数"}

        settings, _, projects, _ = self.load_configs()
        proj = next((p for p in projects if p.get("id") == pid), None)
        if not proj:
            return 404, {"ok": False, "error": "未找到项目: {}".format(pid)}

        pdir = self.resolve_project_dir(settings, proj)
        pjson = os.path.join(pdir, "project.json")
        if not os.path.isfile(pjson):
            return 404, {"ok": False, "error": "project.json 不存在"}

        now_hm = datetime.now().strftime("%Y-%m-%d %H:%M")
        with _file_lock(os.path.join(pdir, ".board.lock")):
            pdoc, err = _read_json_safe(pjson, {})
            if err or not isinstance(pdoc, dict):
                return 500, {"ok": False, "error": err or "project.json 格式异常"}
            decs = pdoc.get("decisions")
            if not isinstance(decs, list):
                decs = []
                pdoc["decisions"] = decs

            target = next((d for d in decs if isinstance(d, dict) and str(d.get("id", "")) == did), None)

            if action == "resolve":
                if not target:
                    return 404, {"ok": False, "error": "未找到决策: {}".format(did)}
                chosen = str(body.get("chosen") or "").strip()
                note = str(body.get("resolution_note") or "").strip()[:300]
                target["status"] = "resolved"
                target["resolved_at"] = now_hm
                if chosen:
                    target["chosen"] = chosen
                else:
                    target.pop("chosen", None)
                if not note:
                    if chosen:
                        opt = next(
                            (o for o in target.get("options", []) if isinstance(o, dict) and str(o.get("key", "")) == chosen),
                            None,
                        )
                        note = "选方案 {}（{}）".format(chosen, opt.get("label", "")) if opt else "选方案 {}".format(chosen)
                    else:
                        note = "已知晓"
                target["resolution_note"] = note
                pdoc["updated_at"] = now_hm
                _atomic_write_json(pjson, pdoc)
                return 200, {"ok": True, "decision": target, "updated_at": now_hm}

            # action == "reopen"
            from_archive = False
            if not target:
                arch_path = os.path.join(pdir, "archive", "decisions-archived.json")
                if os.path.isfile(arch_path):
                    adoc, aerr = _read_json_safe(arch_path, {"decisions": []})
                    if not aerr and isinstance(adoc, dict) and isinstance(adoc.get("decisions"), list):
                        alist = adoc["decisions"]
                        aidx = next(
                            (i for i, d in enumerate(alist) if isinstance(d, dict) and str(d.get("id", "")) == did),
                            -1,
                        )
                        if aidx >= 0:
                            target = alist.pop(aidx)
                            _atomic_write_json(arch_path, adoc)
                            decs.append(target)
                            from_archive = True
            if not target:
                return 404, {"ok": False, "error": "未找到决策: {}".format(did)}
            target["status"] = "open"
            target.pop("resolved_at", None)
            target.pop("chosen", None)
            target.pop("resolution_note", None)
            pdoc["updated_at"] = now_hm
            _atomic_write_json(pjson, pdoc)
            return 200, {"ok": True, "decision": target, "updated_at": now_hm, "from_archive": from_archive}

    def toggle_record_pin(self, body: Dict[str, Any]) -> Tuple[int, Dict[str, Any]]:
        """Atomically toggle pinned flag on a row in data/<pid>/records.json."""
        pid = str(body.get("project_id", "")).strip()
        row_id = str(body.get("row_id", "")).strip()
        pinned = bool(body.get("pinned", False))
        if not pid or not row_id:
            return 400, {"ok": False, "error": "缺少 project_id 或 row_id"}

        settings, _, projects, _ = self.load_configs()
        proj = next((p for p in projects if p.get("id") == pid), None)
        if not proj:
            return 404, {"ok": False, "error": "未找到项目: {}".format(pid)}

        pdir = self.resolve_project_dir(settings, proj)
        rjson = os.path.join(pdir, "records.json")
        if not os.path.isfile(rjson):
            return 404, {"ok": False, "error": "records.json 不存在"}

        with _file_lock(os.path.join(pdir, ".board.lock")):
            rdoc, err = _read_json_safe(rjson, {})
            if err or not isinstance(rdoc, dict):
                return 500, {"ok": False, "error": err or "records.json 格式异常"}
            rows = rdoc.get("rows", [])
            target = next((r for r in rows if isinstance(r, dict) and r.get("id") == row_id), None)
            if not target:
                return 404, {"ok": False, "error": "未找到记录: {}".format(row_id)}
            if pinned:
                target["pinned"] = True
            else:
                target.pop("pinned", None)
            _atomic_write_json(rjson, rdoc)
            return 200, {"ok": True, "row_id": row_id, "pinned": pinned}

    def update_record_fields(self, body: Dict[str, Any]) -> Tuple[int, Dict[str, Any]]:
        """Atomically update user-editable tag and/or note on a row in data/<pid>/records.json."""
        pid = str(body.get("project_id", "")).strip()
        row_id = str(body.get("row_id", "")).strip()
        if not pid or not row_id:
            return 400, {"ok": False, "error": "缺少 project_id 或 row_id"}

        settings, _, projects, _ = self.load_configs()
        proj = next((p for p in projects if p.get("id") == pid), None)
        if not proj:
            return 404, {"ok": False, "error": "未找到项目: {}".format(pid)}

        pdir = self.resolve_project_dir(settings, proj)
        rjson = os.path.join(pdir, "records.json")
        if not os.path.isfile(rjson):
            return 404, {"ok": False, "error": "records.json 不存在"}

        allowed_levels = ("gray", "green", "blue", "orange", "red")
        with _file_lock(os.path.join(pdir, ".board.lock")):
            rdoc, err = _read_json_safe(rjson, {})
            if err or not isinstance(rdoc, dict):
                return 500, {"ok": False, "error": err or "records.json 格式异常"}
            rows = rdoc.get("rows", [])
            target = next((r for r in rows if isinstance(r, dict) and r.get("id") == row_id), None)
            if not target:
                return 404, {"ok": False, "error": "未找到记录: {}".format(row_id)}

            if "tag" in body:
                raw_tag = body.get("tag")
                if isinstance(raw_tag, dict) and str(raw_tag.get("text") or "").strip():
                    txt = str(raw_tag.get("text") or "").strip()[:32]
                    lvl = str(raw_tag.get("level") or "gray").strip().lower()
                    if lvl not in allowed_levels:
                        lvl = "gray"
                    target["tag"] = {"text": txt, "level": lvl}
                else:
                    target.pop("tag", None)

            if "note" in body:
                note_txt = str(body.get("note") or "").strip()[:300]
                if note_txt:
                    target["note"] = note_txt
                else:
                    target.pop("note", None)

            _atomic_write_json(rjson, rdoc)
            return 200, {
                "ok": True,
                "row_id": row_id,
                "tag": target.get("tag"),
                "note": target.get("note", ""),
            }

    def toggle_timeline_pin(self, body: Dict[str, Any]) -> Tuple[int, Dict[str, Any]]:
        """Atomically toggle in-place highlight (pinned) on a timeline entry (hot or archived)."""
        pid = str(body.get("project_id", "")).strip()
        ts = str(body.get("ts") or "")
        text = str(body.get("text") or "")
        pinned = bool(body.get("pinned", False))
        if not pid or (not ts and not text):
            return 400, {"ok": False, "error": "缺少 project_id 或时间线标识"}

        settings, _, projects, _ = self.load_configs()
        proj = next((p for p in projects if p.get("id") == pid), None)
        if not proj:
            return 404, {"ok": False, "error": "未找到项目: {}".format(pid)}

        pdir = self.resolve_project_dir(settings, proj)
        candidates = [os.path.join(pdir, "timeline.jsonl")]
        arch_dir = os.path.join(pdir, "archive")
        if os.path.isdir(arch_dir):
            candidates.extend(sorted(glob.glob(os.path.join(arch_dir, "timeline-*.jsonl")), reverse=True))

        with _file_lock(os.path.join(pdir, ".board.lock")):
            for fp in candidates:
                if not os.path.isfile(fp):
                    continue
                items, err = _read_jsonl_safe(fp)
                if err and not items:
                    continue
                # Search from newest to oldest so matching entry updates predictably
                for idx in range(len(items) - 1, -1, -1):
                    it = items[idx]
                    if str(it.get("ts") or "") == ts and str(it.get("text") or "") == text:
                        if pinned:
                            it["pinned"] = True
                        else:
                            it.pop("pinned", None)
                        _atomic_write_jsonl(fp, items)
                        return 200, {"ok": True, "pinned": pinned}
        return 404, {"ok": False, "error": "未找到对应时间线记录"}

    def load_archive(self, project_id: str, arch_type: str) -> Dict[str, Any]:
        settings, _, projects, _ = self.load_configs()
        proj = next((p for p in projects if p.get("id") == project_id), None)
        if not proj:
            return {"ok": False, "error": "未知项目: {}".format(project_id), "items": []}
        arch_dir = os.path.join(self.resolve_project_dir(settings, proj), "archive")
        if arch_type == "timeline":
            files = sorted(glob.glob(os.path.join(arch_dir, "timeline-*.jsonl")))
            all_items: List[Dict[str, Any]] = []
            for fp in files:
                items, _ = _read_jsonl_safe(fp)
                all_items.extend(items)
            return {"ok": True, "items": all_items, "files": [os.path.basename(f) for f in files]}
        if arch_type == "decisions":
            doc, err = _read_json_safe(os.path.join(arch_dir, "decisions-archived.json"), {"decisions": []})
            return {
                "ok": err is None,
                "error": err,
                "items": doc.get("decisions", []) if isinstance(doc, dict) else [],
            }
        return {"ok": False, "error": "不支持的归档类型", "items": []}

    def collect_allowed_log_paths(self, project_id: str, server_id: str = "") -> Set[str]:
        """Strict whitelist: only log paths registered in records.json or remote runs for the server."""
        allowed: Set[str] = set()
        settings, _, projects, _ = self.load_configs()
        proj = next((p for p in projects if p.get("id") == project_id), None)
        if not proj:
            return allowed
        pdir = self.resolve_project_dir(settings, proj)
        rdoc, _ = _read_json_safe(os.path.join(pdir, "records.json"), {})
        for row in rdoc.get("rows", []) if isinstance(rdoc, dict) else []:
            if not isinstance(row, dict):
                continue
            lp = row.get("log_path")
            if not lp:
                continue
            row_srv = str(row.get("server") or "").strip()
            if server_id and row_srv and row_srv != server_id:
                continue
            allowed.add(lp)
        cand_sids = [server_id] if server_id else list(proj.get("servers", []))
        for sid in cand_sids:
            if not sid:
                continue
            with self.probe_mgr._lock:
                srv_data = self.probe_mgr._mem_cache.get(sid)
            if not srv_data:
                srv_data = self.probe_mgr._load_disk_cache(sid)
            if srv_data:
                for r in srv_data.get("runs_by_project", {}).get(project_id, []):
                    lp = r.get("log_path")
                    if lp:
                        allowed.add(lp)
        return allowed


def make_handler(ctx: BoardContext):
    class BoardRequestHandler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, fmt: str, *args: Any) -> None:
            return

        def _send_json(
            self,
            obj: Any,
            status: int = 200,
            extra_headers: Optional[Dict[str, str]] = None,
        ) -> None:
            body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-cache")
            if extra_headers:
                for k, v in extra_headers.items():
                    self.send_header(k, v)
            self.end_headers()
            self.wfile.write(body)

        def _send_empty(self, status: int, extra_headers: Optional[Dict[str, str]] = None) -> None:
            self.send_response(status)
            self.send_header("Content-Length", "0")
            if extra_headers:
                for k, v in extra_headers.items():
                    self.send_header(k, v)
            self.end_headers()

        def _read_post_json(self) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
            try:
                length = int(self.headers.get("Content-Length", "0"))
            except ValueError:
                return None, "无效 Content-Length"
            if length < 0 or length > MAX_POST_BYTES:
                return None, "请求体超出限制"
            raw = self.rfile.read(length) if length > 0 else b"{}"
            try:
                data = json.loads(raw.decode("utf-8"))
                if not isinstance(data, dict):
                    return None, "请求体必须是 JSON 对象"
                return data, None
            except Exception as exc:
                return None, "JSON 解析失败: {}".format(exc)

        def do_GET(self) -> None:
            parsed = urllib.parse.urlparse(self.path)
            path = parsed.path
            qs = urllib.parse.parse_qs(parsed.query)

            if path in ("/", "/index.html"):
                html_path = os.path.join(ctx.base_dir, "index.html")
                if not os.path.isfile(html_path):
                    self._send_json({"error": "index.html not found"}, status=404)
                    return
                with open(html_path, "rb") as fh:
                    raw = fh.read()
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(raw)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(raw)
                return

            if path == "/manifest.json":
                mf_path = os.path.join(ctx.base_dir, "manifest.json")
                if not os.path.isfile(mf_path):
                    self._send_json({"error": "manifest.json not found"}, status=404)
                    return
                with open(mf_path, "rb") as fh:
                    raw = fh.read()
                self.send_response(200)
                self.send_header("Content-Type", "application/manifest+json; charset=utf-8")
                self.send_header("Content-Length", str(len(raw)))
                self.send_header("Cache-Control", "no-cache")
                self.end_headers()
                self.wfile.write(raw)
                return

            asset_map = {
                "/favicon.ico": ("assets", "favicon.png", "image/png"),
                "/assets/favicon.png": ("assets", "favicon.png", "image/png"),
                "/assets/icon-192.png": ("assets", "icon-192.png", "image/png"),
                "/assets/icon-512.png": ("assets", "icon-512.png", "image/png"),
            }
            if path in asset_map:
                sub, fname, ctype = asset_map[path]
                fp = os.path.join(ctx.base_dir, sub, fname)
                if not os.path.isfile(fp):
                    self._send_empty(404)
                    return
                with open(fp, "rb") as fh:
                    raw = fh.read()
                self.send_response(200)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(raw)))
                self.send_header("Cache-Control", "public, max-age=86400")
                self.end_headers()
                self.wfile.write(raw)
                return

            if path == "/api/health":
                self._send_json(
                    {"ok": True, "version": APP_VERSION, "pid": os.getpid(), "port": ctx.settings.get("port", 9999)}
                )
                return

            if path == "/api/local":
                etag = ctx.compute_local_etag()
                if self.headers.get("If-None-Match") == etag:
                    self._send_empty(304, {"ETag": etag})
                    return
                self._send_json(ctx.build_local_payload(), status=200, extra_headers={"ETag": etag})
                return

            if path == "/api/todos":
                self._send_json(ctx.get_todos())
                return

            if path == "/api/remote":
                scope = (qs.get("scope") or ["global"])[0]
                project_id = (qs.get("project_id") or [""])[0]
                server_id = (qs.get("server_id") or [""])[0].strip()
                force = (qs.get("force") or ["0"])[0] in ("1", "true", "yes")
                settings, servers, projects, _ = ctx.load_configs()

                if server_id:
                    target_servers = [s for s in servers if s.get("id") == server_id]
                elif scope == "project" and project_id:
                    proj = next((p for p in projects if p.get("id") == project_id), None)
                    wanted_ids = set(proj.get("servers", [])) if proj else set()
                    target_servers = [s for s in servers if s.get("id") in wanted_ids]
                else:
                    target_servers = list(servers)

                srv_name_map = {
                    str(s.get("id") or ""): str(s.get("name") or "")
                    for s in servers
                    if isinstance(s, dict)
                }
                projects_by_server: Dict[str, List[Dict[str, Any]]] = {}
                for proj in projects:
                    if proj.get("archived"):
                        continue
                    pdir = ctx.resolve_project_dir(settings, proj)
                    pdoc, _ = _read_json_safe(os.path.join(pdir, "project.json"), {})
                    raw_repo = pdoc.get("remote_repo") if isinstance(pdoc, dict) else None
                    for sid in proj.get("servers", []):
                        repo_paths: List[str] = []
                        if isinstance(raw_repo, str) and raw_repo.strip():
                            repo_paths = [raw_repo.strip()]
                        elif isinstance(raw_repo, list):
                            repo_paths = [str(x).strip() for x in raw_repo if str(x or "").strip()]
                        elif isinstance(raw_repo, dict):
                            val = raw_repo.get(sid)
                            if val is None and srv_name_map.get(sid):
                                val = raw_repo.get(srv_name_map[sid])
                            if isinstance(val, str) and val.strip():
                                repo_paths = [val.strip()]
                            elif isinstance(val, list):
                                repo_paths = [str(x).strip() for x in val if str(x or "").strip()]
                        p_entry = dict(proj)
                        p_entry["remote_repos"] = repo_paths
                        projects_by_server.setdefault(sid, []).append(p_entry)

                results = ctx.probe_mgr.probe_servers(
                    target_servers, projects_by_server, force=force
                )
                self._send_json(
                    {
                        "servers": results,
                        "queried_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                    }
                )
                return

            if path == "/api/archive":
                project_id = (qs.get("project_id") or [""])[0]
                arch_type = (qs.get("type") or ["timeline"])[0]
                self._send_json(ctx.load_archive(project_id, arch_type))
                return

            if path == "/api/log":
                project_id = (qs.get("project_id") or [""])[0]
                server_id = (qs.get("server") or [""])[0]
                log_path = (qs.get("log_path") or [""])[0]
                lines_raw = (qs.get("lines") or ["100"])[0]
                lines = int(lines_raw) if lines_raw.isdigit() else 100

                allowed = ctx.collect_allowed_log_paths(project_id, server_id=server_id)
                if not log_path or log_path not in allowed:
                    self._send_json(
                        {"ok": False, "error": "拒绝读取未登记在项目记录中的日志路径", "lines": []},
                        status=403,
                    )
                    return

                _, servers, _, _ = ctx.load_configs()
                if server_id:
                    srv = next((s for s in servers if s.get("id") == server_id), None)
                    if not srv:
                        self._send_json(
                            {"ok": False, "error": "未找到关联服务器: {}".format(server_id), "lines": []},
                            status=404,
                        )
                        return
                    self._send_json(ctx.probe_mgr.fetch_log_tail(srv, log_path, lines=lines))
                    return

                local_lp = os.path.expanduser(log_path)
                if os.path.isfile(local_lp):
                    try:
                        n_lines = max(10, min(300, lines))
                        with open(local_lp, "r", encoding="utf-8", errors="replace") as fh:
                            tail = [ln.rstrip("\r\n") for ln in collections.deque(fh, maxlen=n_lines)]
                        self._send_json(
                            {
                                "ok": True,
                                "log_path": log_path,
                                "lines": tail,
                                "fetched_at": datetime.now().strftime("%H:%M:%S"),
                            }
                        )
                        return
                    except Exception as exc:
                        self._send_json({"ok": False, "error": str(exc), "lines": []})
                        return

                self._send_json(
                    {"ok": False, "error": "未找到关联服务器或本地日志文件", "lines": []},
                    status=404,
                )
                return

            self._send_json({"error": "Not found"}, status=404)

        def do_POST(self) -> None:
            origin = (self.headers.get("Origin") or "").strip()
            if origin and not (
                origin.startswith("http://127.0.0.1:")
                or origin.startswith("http://localhost:")
                or origin in ("http://127.0.0.1", "http://localhost")
            ):
                self._send_json({"ok": False, "error": "拒绝跨源写请求"}, status=403)
                return
            parsed = urllib.parse.urlparse(self.path)
            path = parsed.path
            body, err = self._read_post_json()
            if err or body is None:
                self._send_json({"ok": False, "error": err or "请求体无效"}, status=400)
                return

            if path == "/api/todos":
                items = body.get("items")
                if not isinstance(items, list):
                    self._send_json({"ok": False, "error": "items 必须是列表"}, status=400)
                    return
                self._send_json(ctx.save_todos(items), status=200)
                return

            if path == "/api/projects/manage":
                status, res = ctx.manage_project(body)
                self._send_json(res, status=status)
                return

            if path == "/api/projects/step":
                status, res = ctx.toggle_roadmap_step(body)
                self._send_json(res, status=status)
                return

            if path == "/api/projects/decision":
                status, res = ctx.update_decision_status(body)
                self._send_json(res, status=status)
                return

            if path == "/api/records/pin":
                status, res = ctx.toggle_record_pin(body)
                self._send_json(res, status=status)
                return

            if path == "/api/records/update":
                status, res = ctx.update_record_fields(body)
                self._send_json(res, status=status)
                return

            if path == "/api/timeline/mark":
                status, res = ctx.toggle_timeline_pin(body)
                self._send_json(res, status=status)
                return

            if path == "/api/servers/disks":
                status, res = ctx.update_server_disks(body)
                self._send_json(res, status=status)
                return

            if path == "/api/servers/save":
                status, res = ctx.save_server(body)
                self._send_json(res, status=status)
                return

            if path == "/api/servers/delete":
                status, res = ctx.delete_server(body)
                self._send_json(res, status=status)
                return

            if path == "/api/projects/servers":
                status, res = ctx.update_project_servers(body)
                self._send_json(res, status=status)
                return

            self._send_json({"error": "Not found"}, status=404)

    return BoardRequestHandler


def main() -> None:
    ctx = BoardContext(BASE_DIR)
    host = ctx.settings.get("host", "127.0.0.1")
    port = int(ctx.settings.get("port", 9999))
    if host != "127.0.0.1":
        host = "127.0.0.1"

    class ReusableThreadingHTTPServer(ThreadingHTTPServer):
        allow_reuse_address = True
        daemon_threads = True

        def handle_error(self, request: Any, client_address: Any) -> None:
            import sys
            exc = sys.exc_info()[1]
            if isinstance(exc, (BrokenPipeError, ConnectionResetError)):
                return
            super().handle_error(request, client_address)

    httpd = ReusableThreadingHTTPServer((host, port), make_handler(ctx))
    print("Research Board V2 listening on http://{}:{}".format(host, port), flush=True)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()


if __name__ == "__main__":
    main()
