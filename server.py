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
import fcntl
import glob
import hashlib
import json
import os
import urllib.parse
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Dict, Iterator, List, Optional, Set, Tuple

from remote_probe import RemoteProbeManager

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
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


def _atomic_write_json(path: str, obj: Any) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = "{}.tmp.{}".format(path, os.getpid())
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(obj, fh, ensure_ascii=False, indent=2)
        fh.write("\n")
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

    def load_configs(self) -> Tuple[Dict[str, Any], List[Dict[str, Any]], List[Dict[str, Any]], Dict[str, str]]:
        errors: Dict[str, str] = {}
        settings, e1 = _read_json_safe(os.path.join(self.base_dir, "config", "settings.json"), {})
        if e1:
            errors["config/settings.json"] = e1
        servers_doc, e2 = _read_json_safe(os.path.join(self.base_dir, "config", "servers.json"), {"servers": []})
        if e2:
            errors["config/servers.json"] = e2
        projects_doc, e3 = _read_json_safe(self.projects_cfg_path(), {"projects": []})
        if e3:
            errors["config/projects.json"] = e3
        self.settings = settings or self.settings
        self.probe_mgr.settings = self.settings
        return (
            self.settings,
            servers_doc.get("servers", []),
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
            self._stat_sig(os.path.join(self.base_dir, "config", "settings.json")),
            self._stat_sig(os.path.join(self.base_dir, "config", "servers.json")),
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
            has_timeline_archive = bool(glob.glob(os.path.join(arch_dir, "timeline-*.jsonl")))
            has_decision_archive = os.path.isfile(os.path.join(arch_dir, "decisions-archived.json"))

            data_by_project[pid] = {
                "project_dir": pdir,
                "project": {
                    "title": pdoc.get("title") or proj.get("name") or pid,
                    "goal": pdoc.get("goal", ""),
                    "stage": pdoc.get("stage", ""),
                    "updated_at": pdoc.get("updated_at", ""),
                    "decisions": pdoc.get("decisions", []) if isinstance(pdoc.get("decisions"), list) else [],
                    "roadmap": pdoc.get("roadmap", []) if isinstance(pdoc.get("roadmap"), list) else [],
                },
                "records": rdoc if isinstance(rdoc, dict) else None,
                "timeline": tl_items,
                "has_timeline_archive": has_timeline_archive,
                "has_decision_archive": has_decision_archive,
                "file_errors": file_errors,
            }

        todos_doc, todos_err = _read_json_safe(self.todos_path(), {"items": []})
        if todos_err:
            cfg_errors["data/todos.json"] = todos_err
        todos_items = todos_doc.get("items", []) if isinstance(todos_doc, dict) else []

        return {
            "settings": {
                "port": settings.get("port", 9999),
                "remote_cooldown_sec": settings.get("remote_cooldown_sec", 15),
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
        for raw in items:
            if not isinstance(raw, dict):
                continue
            title = str(raw.get("title", "")).strip()
            if not title:
                continue
            due = raw.get("due")
            due_str = str(due).strip() if due else None
            if due_str and len(due_str) != 10:
                due_str = None
            cleaned.append(
                {
                    "id": str(raw.get("id") or "td-{}".format(int(datetime.now().timestamp() * 1000))),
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

    def load_archive(self, project_id: str, arch_type: str) -> Dict[str, Any]:
        settings, _, projects, _ = self.load_configs()
        proj = next((p for p in projects if p.get("id") == project_id), None)
        if not proj:
            return {"ok": False, "error": "未知项目: {}".format(project_id), "items": []}
        arch_dir = os.path.join(self.resolve_project_dir(settings, proj), "archive")
        if arch_type == "timeline":
            files = sorted(glob.glob(os.path.join(arch_dir, "timeline-*.jsonl")), reverse=True)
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

    def collect_allowed_log_paths(self, project_id: str) -> Set[str]:
        """Strict whitelist: only log paths registered in records.json or remote runs."""
        allowed: Set[str] = set()
        settings, _, projects, _ = self.load_configs()
        proj = next((p for p in projects if p.get("id") == project_id), None)
        if not proj:
            return allowed
        pdir = self.resolve_project_dir(settings, proj)
        rdoc, _ = _read_json_safe(os.path.join(pdir, "records.json"), {})
        for row in rdoc.get("rows", []) if isinstance(rdoc, dict) else []:
            lp = row.get("log_path") if isinstance(row, dict) else None
            if lp:
                allowed.add(lp)
        for sid in proj.get("servers", []):
            srv_data = self.probe_mgr._mem_cache.get(sid) or self.probe_mgr._load_disk_cache(sid)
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

            if path == "/api/health":
                self._send_json(
                    {"ok": True, "version": "0.2.0", "pid": os.getpid(), "port": ctx.settings.get("port", 9999)}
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
                force = (qs.get("force") or ["0"])[0] in ("1", "true", "yes")
                _, servers, projects, _ = ctx.load_configs()

                if scope == "project" and project_id:
                    proj = next((p for p in projects if p.get("id") == project_id), None)
                    wanted_ids = set(proj.get("servers", [])) if proj else set()
                    target_servers = [s for s in servers if s.get("id") in wanted_ids]
                else:
                    target_servers = list(servers)

                projects_by_server: Dict[str, List[Dict[str, Any]]] = {}
                for proj in projects:
                    if proj.get("archived"):
                        continue
                    for sid in proj.get("servers", []):
                        projects_by_server.setdefault(sid, []).append(proj)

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

                allowed = ctx.collect_allowed_log_paths(project_id)
                if not log_path or log_path not in allowed:
                    self._send_json(
                        {"ok": False, "error": "拒绝读取未登记在项目记录中的日志路径", "lines": []},
                        status=403,
                    )
                    return

                _, servers, _, _ = ctx.load_configs()
                srv = next((s for s in servers if s.get("id") == server_id), None)
                if srv:
                    self._send_json(ctx.probe_mgr.fetch_log_tail(srv, log_path, lines=lines))
                    return

                local_lp = os.path.expanduser(log_path)
                if os.path.isfile(local_lp):
                    try:
                        with open(local_lp, "r", encoding="utf-8", errors="replace") as fh:
                            tail = fh.read().splitlines()[-max(10, min(300, lines)):]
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

            if path == "/api/records/pin":
                status, res = ctx.toggle_record_pin(body)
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
