#!/usr/bin/env python3
"""Research Board local web server (100% Python 3.8+ stdlib, zero polling).

- ThreadingHTTPServer bound strictly to 127.0.0.1:<port>
- Fast ETag / 304 Not Modified via os.stat() fingerprint (<0.2ms when unchanged)
- Per-file JSON fault tolerance (corrupted file shows inline error, never blanks page)
- On-demand concurrent remote SSH probe + whitelisted log tail viewer
"""
from __future__ import annotations

import glob
import hashlib
import json
import os
import sys
import urllib.parse
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Dict, List, Optional, Set, Tuple

from remote_probe import RemoteProbeManager

BASE_DIR = os.path.dirname(os.path.abspath(__file__))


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
    err = "部分行解析失败（已自动跳过）: " + "; ".join(bad_lines[:3]) if bad_lines else None
    return items, err


class BoardContext:
    """Holds config paths and on-demand remote probe manager."""

    def __init__(self, base_dir: str) -> None:
        self.base_dir = base_dir
        self.settings, _ = _read_json_safe(
            os.path.join(base_dir, "config", "settings.json"), {}
        )
        self.probe_mgr = RemoteProbeManager(base_dir, self.settings)

    def load_configs(self) -> Tuple[Dict[str, Any], List[Dict[str, Any]], List[Dict[str, Any]], Dict[str, str]]:
        errors: Dict[str, str] = {}
        settings, e1 = _read_json_safe(os.path.join(self.base_dir, "config", "settings.json"), {})
        if e1:
            errors["config/settings.json"] = e1
        servers_doc, e2 = _read_json_safe(os.path.join(self.base_dir, "config", "servers.json"), {"servers": []})
        if e2:
            errors["config/servers.json"] = e2
        projects_doc, e3 = _read_json_safe(os.path.join(self.base_dir, "config", "projects.json"), {"projects": []})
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
        data_root = settings.get("data_dir", "data")
        if not os.path.isabs(data_root):
            data_root = os.path.join(self.base_dir, data_root)
        return os.path.join(data_root, proj["id"])

    def compute_local_etag(self) -> str:
        """Ultra-fast os.stat() fingerprint so unchanged focus refreshes return 304."""
        parts: List[str] = []
        cfg_files = [
            os.path.join(self.base_dir, "config", "settings.json"),
            os.path.join(self.base_dir, "config", "servers.json"),
            os.path.join(self.base_dir, "config", "projects.json"),
            os.path.join(self.base_dir, "AGENT_GUIDE.md"),
        ]
        for path in cfg_files:
            parts.append(self._stat_sig(path))

        settings, _, projects, _ = self.load_configs()
        for proj in projects:
            pdir = self.resolve_project_dir(settings, proj)
            for fname in ("meta.json", "decisions.json", "roadmap.json", "experiments.json", "timeline.jsonl"):
                parts.append(self._stat_sig(os.path.join(pdir, fname)))
            arch_dir = os.path.join(pdir, "archive")
            if os.path.isdir(arch_dir):
                for af in sorted(os.listdir(arch_dir)):
                    parts.append(self._stat_sig(os.path.join(arch_dir, af)))

        digest = hashlib.md5("|".join(parts).encode("utf-8")).hexdigest()[:16]
        return '"{}"'.format(digest)

    @staticmethod
    def _stat_sig(path: str) -> str:
        try:
            st = os.stat(path)
            return "{}:{}:{}".format(path, getattr(st, "st_mtime_ns", int(st.st_mtime * 1e9)), st.st_size)
        except OSError:
            return "{}:missing".format(path)

    def build_local_payload(self) -> Dict[str, Any]:
        settings, servers, projects, cfg_errors = self.load_configs()
        data_by_project: Dict[str, Dict[str, Any]] = {}

        for proj in projects:
            pid = proj["id"]
            pdir = self.resolve_project_dir(settings, proj)
            file_errors: Dict[str, str] = {}

            meta, err = _read_json_safe(os.path.join(pdir, "meta.json"), {})
            if err:
                file_errors["meta.json"] = err
            dec_doc, err = _read_json_safe(os.path.join(pdir, "decisions.json"), {"decisions": []})
            if err:
                file_errors["decisions.json"] = err
            rm_doc, err = _read_json_safe(os.path.join(pdir, "roadmap.json"), {"stages": []})
            if err:
                file_errors["roadmap.json"] = err
            exp_doc, err = _read_json_safe(os.path.join(pdir, "experiments.json"), {"experiments": []})
            if err:
                file_errors["experiments.json"] = err
            tl_items, err = _read_jsonl_safe(os.path.join(pdir, "timeline.jsonl"))
            if err:
                file_errors["timeline.jsonl"] = err

            arch_dir = os.path.join(pdir, "archive")
            has_timeline_archive = bool(glob.glob(os.path.join(arch_dir, "timeline-*.jsonl")))
            has_decision_archive = os.path.isfile(os.path.join(arch_dir, "decisions-archived.json"))

            data_by_project[pid] = {
                "project_dir": pdir,
                "meta": meta,
                "decisions": dec_doc.get("decisions", []) if isinstance(dec_doc, dict) else [],
                "stages": rm_doc.get("stages", []) if isinstance(rm_doc, dict) else [],
                "experiments": exp_doc.get("experiments", []) if isinstance(exp_doc, dict) else [],
                "timeline": tl_items,
                "has_timeline_archive": has_timeline_archive,
                "has_decision_archive": has_decision_archive,
                "file_errors": file_errors,
            }

        guide_path = os.path.join(self.base_dir, "AGENT_GUIDE.md")
        return {
            "settings": {
                "port": settings.get("port", 9999),
                "remote_cooldown_sec": settings.get("remote_cooldown_sec", 15),
                "board_root": self.base_dir,
                "guide_path": guide_path,
            },
            "servers": servers,
            "projects": projects,
            "data_by_project": data_by_project,
            "config_errors": cfg_errors,
            "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        }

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
        """Strict whitelist: only log paths registered in local experiments or remote runs."""
        allowed: Set[str] = set()
        settings, _, projects, _ = self.load_configs()
        proj = next((p for p in projects if p.get("id") == project_id), None)
        if not proj:
            return allowed
        pdir = self.resolve_project_dir(settings, proj)
        exp_doc, _ = _read_json_safe(os.path.join(pdir, "experiments.json"), {"experiments": []})
        for exp in exp_doc.get("experiments", []) if isinstance(exp_doc, dict) else []:
            lp = (exp.get("repro") or {}).get("log_path")
            if lp:
                allowed.add(lp)
        # Also include cached/in-memory remote runs for this project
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
            # Keep server.log concise and low-write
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
                    {
                        "ok": True,
                        "pid": os.getpid(),
                        "port": ctx.settings.get("port", 9999),
                    }
                )
                return

            if path == "/api/local":
                etag = ctx.compute_local_etag()
                if self.headers.get("If-None-Match") == etag:
                    self._send_empty(304, {"ETag": etag})
                    return
                payload = ctx.build_local_payload()
                self._send_json(payload, status=200, extra_headers={"ETag": etag})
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
                    res = ctx.probe_mgr.fetch_log_tail(srv, log_path, lines=lines)
                    self._send_json(res)
                    return

                # Fallback: local log file if it exists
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

    return BoardRequestHandler


def main() -> None:
    ctx = BoardContext(BASE_DIR)
    host = ctx.settings.get("host", "127.0.0.1")
    port = int(ctx.settings.get("port", 9999))
    if host != "127.0.0.1":
        # Safety guardrail: V1 strictly binds localhost only
        host = "127.0.0.1"

    class ReusableThreadingHTTPServer(ThreadingHTTPServer):
        allow_reuse_address = True
        daemon_threads = True

    httpd = ReusableThreadingHTTPServer((host, port), make_handler(ctx))
    print("Research Board listening on http://{}:{}".format(host, port), flush=True)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()


if __name__ == "__main__":
    main()
