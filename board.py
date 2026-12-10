#!/usr/bin/env python3
"""Minimal safe CLI helper for local AI agents (Research Board V2).

- 100% Python 3.8+ standard library.
- fcntl file locking + atomic write (tmp + os.replace) for JSON; append-only timeline.jsonl.
- Matches V2 '2 required + 1 optional' schema: project.json, timeline.jsonl, optional records.json.
"""
from __future__ import annotations

import argparse
import contextlib
import fcntl
import json
import os
import re
import threading
from datetime import datetime
from typing import Any, Dict, Iterator, List, Optional

BASE_DIR = os.path.dirname(os.path.abspath(__file__))


def _load_json(path: str, default: Any) -> Any:
    if not os.path.isfile(path):
        return default
    with open(path, "r", encoding="utf-8") as fh:
        return json.load(fh)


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


def _parse_flex_meta(raw: str) -> Any:
    """Parse string, JSON object, or JSON array metadata cleanly."""
    s = str(raw or "").strip()
    if not s:
        return ""
    if s[0] in ("{", "["):
        return json.loads(s)
    return s


def _apply_optional_meta(pdoc: Dict[str, Any], args: argparse.Namespace) -> None:
    for attr, key in (
        ("local_repo", "local_repo"),
        ("remote_repo", "remote_repo"),
        ("env", "env"),
        ("data_paths", "data_paths"),
        ("docs", "docs"),
    ):
        raw = getattr(args, attr, None)
        if raw is None:
            continue
        val = _parse_flex_meta(raw) if attr != "local_repo" else str(raw).strip()
        if val:
            pdoc[key] = val
        else:
            pdoc.pop(key, None)


def _resolve_project_dir(project_id: str) -> str:
    settings = _load_json(os.path.join(BASE_DIR, "config", "settings.json"), {})
    projects_cfg = _load_json(os.path.join(BASE_DIR, "config", "projects.json"), {})
    data_root = settings.get("data_dir", "data")
    if not os.path.isabs(data_root):
        data_root = os.path.join(BASE_DIR, data_root)

    for proj in projects_cfg.get("projects", []):
        if proj.get("id") == project_id:
            if proj.get("board_dir"):
                return os.path.expanduser(proj["board_dir"])
            return os.path.join(data_root, project_id)
    raise SystemExit("ERROR: project_id '{}' not found in config/projects.json".format(project_id))


@contextlib.contextmanager
def _project_lock(project_dir: str) -> Iterator[None]:
    os.makedirs(project_dir, exist_ok=True)
    lock_path = os.path.join(project_dir, ".board.lock")
    fh = open(lock_path, "a+", encoding="utf-8")
    try:
        fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
        yield
    finally:
        try:
            fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
        finally:
            fh.close()


def _parse_json_arg(json_str: Optional[str], file_path: Optional[str]) -> Any:
    if file_path:
        with open(os.path.expanduser(file_path), "r", encoding="utf-8") as fh:
            return json.load(fh)
    if json_str:
        return json.loads(json_str)
    raise SystemExit("ERROR: must provide --json or --file")


def _now_str() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M")


def _touch_project(pdoc: Dict[str, Any]) -> None:
    pdoc["updated_at"] = _now_str()


def _archive_timeline_locked(pdir: str, keep: int = 100) -> int:
    """Move oldest timeline lines beyond `keep` into archive/timeline-YYYY-MM.jsonl (caller holds lock)."""
    tpath = os.path.join(pdir, "timeline.jsonl")
    if not os.path.isfile(tpath):
        return 0
    with open(tpath, "r", encoding="utf-8") as fh:
        lines = [ln for ln in fh.read().splitlines() if ln.strip()]
    keep = max(10, int(keep))
    if len(lines) <= keep:
        return 0
    archive_dir = os.path.join(pdir, "archive")
    os.makedirs(archive_dir, exist_ok=True)
    to_archive, to_keep = lines[:-keep], lines[-keep:]
    buckets: Dict[str, List[str]] = {}
    for ln in to_archive:
        month = "legacy"
        try:
            ts = str(json.loads(ln).get("ts", ""))
            if len(ts) >= 7 and ts[4] == "-":
                month = ts[:7]
        except Exception:
            pass
        buckets.setdefault(month, []).append(ln)
    for month, blines in buckets.items():
        apath = os.path.join(archive_dir, "timeline-{}.jsonl".format(month))
        with open(apath, "a", encoding="utf-8") as afh:
            for bl in blines:
                afh.write(bl + "\n")
    tmp = "{}.tmp.{}".format(tpath, os.getpid())
    with open(tmp, "w", encoding="utf-8") as wfh:
        for kl in to_keep:
            wfh.write(kl + "\n")
    os.replace(tmp, tpath)
    return len(to_archive)


# ----------------------------------------------------------------------
# Subcommands
# ----------------------------------------------------------------------
def cmd_init(args: argparse.Namespace) -> None:
    pid = str(args.project or "").strip()
    if not re.match(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$", pid):
        raise SystemExit("ERROR: project id must match ^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")
    name = str(args.name or "").strip()
    if not name:
        raise SystemExit("ERROR: --name cannot be empty")

    settings = _load_json(os.path.join(BASE_DIR, "config", "settings.json"), {})
    data_root = settings.get("data_dir", "data")
    if not os.path.isabs(data_root):
        data_root = os.path.join(BASE_DIR, data_root)

    servers_list: Optional[List[str]] = None
    if args.servers is not None:
        servers_list = [s.strip() for s in args.servers.split(",") if s.strip()]

    cfg_path = os.path.join(BASE_DIR, "config", "projects.json")
    cfg_lock = os.path.join(BASE_DIR, "config", ".projects.lock")
    created_cfg = False
    with _file_lock(cfg_lock):
        doc = _load_json(cfg_path, {"projects": []})
        projects = doc.setdefault("projects", [])
        existing = next((p for p in projects if p.get("id") == pid), None)
        if existing is None:
            entry: Dict[str, Any] = {
                "id": pid,
                "name": name[:80],
                "servers": servers_list or [],
                "archived": False,
            }
            projects.append(entry)
            created_cfg = True
        else:
            existing["name"] = name[:80]
            if servers_list is not None:
                existing["servers"] = servers_list
        _atomic_write_json(cfg_path, doc)

    pdir = _resolve_project_dir(pid)
    ppath = os.path.join(pdir, "project.json")
    tpath = os.path.join(pdir, "timeline.jsonl")
    with _project_lock(pdir):
        if os.path.isfile(ppath):
            pdoc = _load_json(ppath, {})
            pdoc["title"] = name[:80]
            if args.goal is not None:
                pdoc["goal"] = args.goal.strip()
            if args.stage is not None:
                pdoc["stage"] = args.stage.strip()
            _apply_optional_meta(pdoc, args)
            _touch_project(pdoc)
            _atomic_write_json(ppath, pdoc)
        else:
            pdoc = {
                "title": name[:80],
                "goal": (args.goal or "").strip(),
                "stage": (args.stage or "").strip(),
                "updated_at": _now_str(),
                "decisions": [],
                "roadmap": [],
            }
            _apply_optional_meta(pdoc, args)
            _atomic_write_json(ppath, pdoc)
        if not os.path.isfile(tpath):
            with open(tpath, "w", encoding="utf-8") as fh:
                fh.write("")

    print("OK project {}: {} ({})".format("initialized" if created_cfg else "updated", pid, pdir))


def cmd_timeline_add(args: argparse.Namespace) -> None:
    pdir = _resolve_project_dir(args.project)
    entry: Dict[str, Any] = {
        "ts": args.ts or _now_str(),
        "text": args.text,
    }
    if args.by:
        entry["by"] = args.by
    if args.tags:
        tags = [t.strip() for t in args.tags.split(",") if t.strip()]
        if tags:
            entry["tags"] = tags
    tpath = os.path.join(pdir, "timeline.jsonl")
    archived = 0
    with _project_lock(pdir):
        with open(tpath, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry, ensure_ascii=False) + "\n")
        # Auto-archive silently once active timeline exceeds 120 lines (keeps latest 100)
        with open(tpath, "r", encoding="utf-8") as rfh:
            count = sum(1 for ln in rfh if ln.strip())
        if count > 120:
            archived = _archive_timeline_locked(pdir, keep=100)
    extra = " (auto-archived {} old lines)".format(archived) if archived else ""
    print("OK timeline added ({}){}".format(entry["ts"], extra))


def cmd_stage(args: argparse.Namespace) -> None:
    pdir = _resolve_project_dir(args.project)
    ppath = os.path.join(pdir, "project.json")
    with _project_lock(pdir):
        pdoc = _load_json(ppath, {})
        if args.stage is not None:
            pdoc["stage"] = args.stage
        if args.goal is not None:
            pdoc["goal"] = args.goal
        _apply_optional_meta(pdoc, args)
        _touch_project(pdoc)
        _atomic_write_json(ppath, pdoc)
    print("OK stage updated: {} ({})".format(args.project, pdoc["updated_at"]))


def _next_decision_id(pdir: str, existing_decisions: List[Dict[str, Any]]) -> str:
    """Generate the next unused d<N> ID across active decisions and archive/decisions*.json(l)."""
    max_num = 0
    seen_ids = set()

    def _record_did(obj: Any) -> None:
        nonlocal max_num
        if not isinstance(obj, dict):
            return
        did = str(obj.get("id") or "").strip()
        if did:
            seen_ids.add(did)
            m = re.match(r"^d(\d+)$", did)
            if m:
                max_num = max(max_num, int(m.group(1)))

    for d in existing_decisions:
        _record_did(d)
    arch_dir = os.path.join(pdir, "archive")
    if os.path.isdir(arch_dir):
        for fname in os.listdir(arch_dir):
            if not fname.startswith("decisions"):
                continue
            fpath = os.path.join(arch_dir, fname)
            if fname.endswith(".json"):
                try:
                    with open(fpath, "r", encoding="utf-8") as fh:
                        doc = json.load(fh)
                    items = doc.get("decisions", []) if isinstance(doc, dict) else (doc if isinstance(doc, list) else [])
                    for item in items:
                        _record_did(item)
                except Exception:
                    pass
            elif fname.endswith(".jsonl"):
                try:
                    with open(fpath, "r", encoding="utf-8") as fh:
                        for line in fh:
                            if not line.strip():
                                continue
                            try:
                                _record_did(json.loads(line))
                            except Exception:
                                continue
                except OSError:
                    pass
    cand_num = max_num + 1
    while "d{}".format(cand_num) in seen_ids:
        cand_num += 1
    return "d{}".format(cand_num)


def _sync_stage_from_roadmap(pdoc: Dict[str, Any]) -> None:
    """Keep project.json 'stage' synced with the current active roadmap stage title."""
    stages = pdoc.get("roadmap")
    if not isinstance(stages, list) or not stages:
        return
    active = next((s for s in stages if isinstance(s, dict) and s.get("status") == "active" and str(s.get("title") or "").strip()), None)
    if active:
        pdoc["stage"] = str(active["title"]).strip()
    elif all(isinstance(s, dict) and s.get("status") == "done" for s in stages):
        last_title = str(stages[-1].get("title") or "").strip()
        if last_title:
            pdoc["stage"] = last_title


def cmd_decision_add(args: argparse.Namespace) -> None:
    pdir = _resolve_project_dir(args.project)
    item = _parse_json_arg(args.json, args.file)
    if not isinstance(item, dict):
        raise SystemExit("ERROR: decision payload must be a JSON object")
    for req in ("title", "options"):
        if not item.get(req):
            raise SystemExit("ERROR: decision missing required field '{}'".format(req))
    item.setdefault("urgency", "normal")
    if item["urgency"] not in ("now", "normal"):
        raise SystemExit("ERROR: urgency must be 'now' or 'normal'")
    item.setdefault("status", "open")

    ppath = os.path.join(pdir, "project.json")
    with _project_lock(pdir):
        pdoc = _load_json(ppath, {})
        decisions = pdoc.setdefault("decisions", [])
        if not str(item.get("id") or "").strip():
            item["id"] = _next_decision_id(pdir, decisions)
        else:
            item["id"] = str(item["id"]).strip()
        replaced = False
        for i, existing in enumerate(decisions):
            if existing.get("id") == item["id"]:
                decisions[i] = item
                replaced = True
                break
        if not replaced:
            decisions.append(item)
        _touch_project(pdoc)
        _atomic_write_json(ppath, pdoc)
    print("OK decision {}: {}".format("updated" if replaced else "added", item["id"]))


def cmd_decision_resolve(args: argparse.Namespace) -> None:
    pdir = _resolve_project_dir(args.project)
    ppath = os.path.join(pdir, "project.json")
    with _project_lock(pdir):
        pdoc = _load_json(ppath, {})
        found = False
        for item in pdoc.get("decisions", []):
            if item.get("id") == args.id:
                item["status"] = "resolved"
                chosen = str(args.chosen or "").strip()
                if chosen:
                    item["chosen"] = chosen
                else:
                    item.pop("chosen", None)
                item["resolved_at"] = _now_str()
                if args.note:
                    item["resolution_note"] = args.note
                elif chosen:
                    opt_label = ""
                    for o in item.get("options") or []:
                        if isinstance(o, dict) and str(o.get("key") or "").strip() == chosen:
                            opt_label = str(o.get("label") or "").strip()
                            break
                    item["resolution_note"] = "选方案 {}（{}）".format(chosen, opt_label) if opt_label else "选方案 {}".format(chosen)
                elif not item.get("resolution_note"):
                    item["resolution_note"] = "已知晓"
                found = True
                break
        if not found:
            raise SystemExit("ERROR: decision '{}' not found".format(args.id))
        _touch_project(pdoc)
        _atomic_write_json(ppath, pdoc)
    print("OK decision resolved: {} -> {}".format(args.id, args.chosen or (args.note or "已知晓")))


def cmd_roadmap_set(args: argparse.Namespace) -> None:
    pdir = _resolve_project_dir(args.project)
    stages = _parse_json_arg(args.json, args.file)
    if not isinstance(stages, list):
        raise SystemExit("ERROR: roadmap payload must be a JSON array of stage objects")
    valid_st = ("done", "active", "todo")
    cleaned: List[Dict[str, Any]] = []
    for idx, st in enumerate(stages):
        if not isinstance(st, dict) or not str(st.get("title") or "").strip():
            raise SystemExit("ERROR: stage[{}] must be an object with non-empty 'title'".format(idx))
        status = str(st.get("status") or "todo").strip()
        if status not in valid_st:
            raise SystemExit("ERROR: stage[{}].status must be one of {}".format(idx, valid_st))
        out_st: Dict[str, Any] = {"title": str(st["title"]).strip(), "status": status}
        if st.get("note"):
            out_st["note"] = str(st["note"]).strip()
        raw_steps = st.get("steps")
        if isinstance(raw_steps, list) and raw_steps:
            csteps: List[Dict[str, Any]] = []
            for sidx, sp in enumerate(raw_steps):
                if not isinstance(sp, dict) or not str(sp.get("text") or "").strip():
                    raise SystemExit("ERROR: stage[{}].steps[{}] missing 'text'".format(idx, sidx))
                sp_st = str(sp.get("status") or "todo").strip()
                if sp_st not in valid_st:
                    raise SystemExit("ERROR: stage[{}].steps[{}].status invalid".format(idx, sidx))
                c_sp: Dict[str, Any] = {"text": str(sp["text"]).strip(), "status": sp_st}
                if sp.get("note"):
                    c_sp["note"] = str(sp["note"]).strip()
                csteps.append(c_sp)
            out_st["steps"] = csteps
        cleaned.append(out_st)

    ppath = os.path.join(pdir, "project.json")
    with _project_lock(pdir):
        pdoc = _load_json(ppath, {})
        pdoc["roadmap"] = cleaned
        _sync_stage_from_roadmap(pdoc)
        _touch_project(pdoc)
        _atomic_write_json(ppath, pdoc)
    print("OK roadmap replaced: {} stage(s) ({})".format(len(cleaned), pdoc["updated_at"]))


def cmd_roadmap_step(args: argparse.Namespace) -> None:
    pdir = _resolve_project_dir(args.project)
    ppath = os.path.join(pdir, "project.json")
    with _project_lock(pdir):
        pdoc = _load_json(ppath, {})
        stages = pdoc.get("roadmap", [])
        if args.stage_index < 0 or args.stage_index >= len(stages):
            raise SystemExit("ERROR: stage-index out of range (0..{})".format(len(stages) - 1))
        st = stages[args.stage_index]
        if args.step_index is not None:
            steps = st.get("steps", [])
            if args.step_index < 0 or args.step_index >= len(steps):
                raise SystemExit("ERROR: step-index out of range (0..{})".format(len(steps) - 1))
            steps[args.step_index]["status"] = args.status
            if args.note is not None:
                steps[args.step_index]["note"] = args.note
        else:
            st["status"] = args.status
            if args.note is not None:
                st["note"] = args.note
        _sync_stage_from_roadmap(pdoc)
        _touch_project(pdoc)
        _atomic_write_json(ppath, pdoc)
    print("OK roadmap updated: stage={} step={}".format(args.stage_index, args.step_index))


def _record_sort_key(row: Dict[str, Any]) -> str:
    d = str(row.get("date") or row.get("ts") or "").strip()
    m = re.match(r"^(\d{4}-\d{2}-\d{2})[ T](\d{2}:\d{2})", d)
    if m:
        return "{} {}".format(m.group(1), m.group(2))
    rid = str(row.get("run_id") or "").strip()
    m = re.match(r"^(\d{4})(\d{2})(\d{2})_(\d{2})(\d{2})(?:\d{2})?(?:_|$)", rid)
    if m:
        return "{}-{}-{} {}:{}".format(m.group(1), m.group(2), m.group(3), m.group(4), m.group(5))
    m = re.match(r"^(\d{4}-\d{2}-\d{2})", d)
    if m:
        return "{} 00:00".format(m.group(1))
    return ""


def _format_duration_dhm(val: Any) -> str:
    """Normalize elapsed seconds or duration string into compact 'dhm' (e.g. '1d2h15m', '1h27m', '11m', '0m')."""
    if val is None or val == "":
        return ""
    total_sec: Optional[float] = None
    if isinstance(val, (int, float)):
        total_sec = max(0.0, float(val))
    else:
        s = str(val).strip()
        if not s:
            return ""
        m = re.match(r"^(?:(\d+)\s*d)?\s*(?:(\d+)\s*h)?\s*(?:(\d+)\s*m)?\s*(?:(\d+)\s*s)?$", s, re.I)
        if m and any(m.groups()):
            total_sec = (
                int(m.group(1) or 0) * 86400
                + int(m.group(2) or 0) * 3600
                + int(m.group(3) or 0) * 60
                + int(m.group(4) or 0)
            )
        else:
            return s
    total_mins = int(total_sec // 60)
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


def cmd_record_upsert(args: argparse.Namespace) -> None:
    pdir = _resolve_project_dir(args.project)
    row = _parse_json_arg(args.json, args.file)
    if not isinstance(row, dict):
        raise SystemExit("ERROR: record row must be a JSON object")
    if not row.get("name") and not isinstance(row.get("cells"), dict):
        raise SystemExit("ERROR: record row must include 'name' (or legacy 'cells' dict)")
    if not row.get("id"):
        if row.get("run_id"):
            row["id"] = str(row["run_id"])
        else:
            slug = re.sub(r"[^a-zA-Z0-9]+", "-", str(row.get("name", "rec"))).strip("-").lower()[:24] or "rec"
            row["id"] = "{}-{}".format(datetime.now().strftime("%m%d-%H%M"), slug)
    if not row.get("date"):
        fin = str(row.get("finished_at") or row.get("ended_at") or "").strip()
        row["date"] = fin[:16] if len(fin) >= 16 else _now_str()
    if row.get("duration") not in (None, ""):
        row["duration"] = _format_duration_dhm(row["duration"])
    elif row.get("duration_sec") is not None:
        row["duration"] = _format_duration_dhm(row["duration_sec"])
    # Normalize empty tag so user-set tags are preserved and blank tags aren't written
    if "tag" in row:
        raw_tag = row.get("tag")
        if not isinstance(raw_tag, dict) or not str(raw_tag.get("text") or "").strip():
            row.pop("tag", None)

    rpath = os.path.join(pdir, "records.json")
    with _project_lock(pdir):
        default_doc = {"tab_label": "实验记录", "rows": []}
        if isinstance(row.get("cells"), dict):
            default_doc["columns"] = list(row["cells"].keys())
        rdoc = _load_json(rpath, default_doc)
        if args.tab_label:
            rdoc["tab_label"] = args.tab_label
        if args.baseline_rule is not None:
            rdoc["baseline_rule"] = args.baseline_rule
        rows = rdoc.setdefault("rows", [])
        replaced = False
        for i, existing in enumerate(rows):
            same_run = row.get("run_id") and existing.get("run_id") == row.get("run_id")
            same_id = existing.get("id") == row.get("id")
            if same_run or same_id:
                if "tag" not in row and "tag" in existing:
                    row["tag"] = existing["tag"]
                if "pinned" not in row and existing.get("pinned"):
                    row["pinned"] = True
                rows[i] = row
                replaced = True
                break
        if not replaced:
            rows.insert(0, row)
        rows.sort(key=_record_sort_key, reverse=True)
        _atomic_write_json(rpath, rdoc)
    print("OK record {}: {}".format("updated" if replaced else "added", row["id"]))
    if not row.get("metrics") and not row.get("cells"):
        print("WARN: record has empty 'metrics' dict (put key scores/losses in metrics for Drawer & Diff)")


def cmd_server_upsert(args: argparse.Namespace) -> None:
    sid = str(args.server or "").strip()
    if not re.match(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$", sid):
        raise SystemExit("ERROR: server id must match ^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")

    cfg_path = os.path.join(BASE_DIR, "config", "servers.json")
    cfg_lock = os.path.join(BASE_DIR, "config", ".servers.lock")
    created = False
    with _file_lock(cfg_lock):
        doc = _load_json(cfg_path, {"servers": []})
        servers: List[Dict[str, Any]] = doc.setdefault("servers", [])
        srv = next((s for s in servers if isinstance(s, dict) and s.get("id") == sid), None)
        if srv is None:
            if not (args.name or "").strip():
                raise SystemExit("ERROR: --name is required when adding a new server")
            srv = {"id": sid, "name": args.name.strip()[:80], "disks": []}
            servers.append(srv)
            created = True
        else:
            if args.name is not None and args.name.strip():
                srv["name"] = args.name.strip()[:80]
            if args.clear_mock:
                srv.pop("mock", None)
                srv.pop("mock_offline", None)
                srv.pop("mock_offline_reason", None)

        for flag_name, flag_val in (
            ("--ssh-host", args.ssh_host),
            ("--host", args.host),
            ("--user", args.user),
            ("--proxy-jump", args.proxy_jump),
        ):
            if flag_val is not None and flag_val.strip().startswith("-"):
                raise SystemExit("ERROR: {} cannot start with '-'".format(flag_name))
        if args.port is not None and not (1 <= int(args.port) <= 65535):
            raise SystemExit("ERROR: --port must be between 1 and 65535")

        if args.ssh_host is not None:
            if args.ssh_host.strip():
                srv["ssh_host"] = args.ssh_host.strip()
            else:
                srv.pop("ssh_host", None)

        if args.remote_board_dir is not None:
            if args.remote_board_dir.strip():
                srv["remote_board_dir"] = args.remote_board_dir.strip()
            else:
                srv.pop("remote_board_dir", None)

        if args.work_dir is not None:
            if args.work_dir.strip():
                srv["work_dir"] = args.work_dir.strip()
            else:
                srv.pop("work_dir", None)

        ssh_updates = any(
            getattr(args, k, None) is not None
            for k in ("host", "port", "user", "auth", "key_path", "proxy_jump", "password_hint")
        )
        if ssh_updates:
            ssh_obj = dict(srv.get("ssh")) if isinstance(srv.get("ssh"), dict) else {}
            if args.host is not None:
                if args.host.strip():
                    ssh_obj["host"] = args.host.strip()
                else:
                    ssh_obj.pop("host", None)
            if args.port is not None:
                ssh_obj["port"] = int(args.port)
            if args.user is not None:
                if args.user.strip():
                    ssh_obj["user"] = args.user.strip()
                else:
                    ssh_obj.pop("user", None)
            if args.auth is not None:
                ssh_obj["auth"] = args.auth
            if args.key_path is not None:
                if args.key_path.strip():
                    ssh_obj["key_path"] = args.key_path.strip()
                else:
                    ssh_obj.pop("key_path", None)
            if args.proxy_jump is not None:
                if args.proxy_jump.strip():
                    ssh_obj["proxy_jump"] = args.proxy_jump.strip()
                else:
                    ssh_obj.pop("proxy_jump", None)
            if args.password_hint is not None:
                if args.password_hint.strip():
                    ssh_obj["password_hint"] = args.password_hint.strip()
                else:
                    ssh_obj.pop("password_hint", None)
            srv["ssh"] = ssh_obj

        if args.disks is not None:
            old_map = {
                str(d.get("mount", "")).strip(): d
                for d in srv.get("disks", [])
                if isinstance(d, dict) and d.get("mount")
            }
            new_disks: List[Dict[str, Any]] = []
            seen_m = set()
            for raw_m in re.split(r"[,，;；]+", args.disks):
                m = raw_m.strip()
                if not m:
                    continue
                if not (m.startswith("/") or m == "~" or m.startswith("~/")):
                    raise SystemExit("ERROR: disk mount must start with '/' or '~': {}".format(m))
                if len(m) > 1 and m.endswith("/"):
                    m = m.rstrip("/") or "/"
                if m in seen_m:
                    continue
                seen_m.add(m)
                prev = old_map.get(m, {})
                entry: Dict[str, Any] = {"mount": m}
                if len(new_disks) == 0:
                    entry["primary"] = True
                entry["warn_gb"] = prev.get("warn_gb", 100)
                entry["danger_gb"] = prev.get("danger_gb", 50)
                new_disks.append(entry)
            srv["disks"] = new_disks

        _atomic_write_json(cfg_path, doc)
    print("OK server {}: {} ({})".format("added" if created else "updated", sid, srv.get("name", sid)))


def cmd_secret(args: argparse.Namespace) -> None:
    sid = str(args.server or "").strip()
    if not sid:
        raise SystemExit("ERROR: --server cannot be empty")
    sec_path = os.path.join(BASE_DIR, "config", ".servers.secrets.json")
    sec_lock = os.path.join(BASE_DIR, "config", ".servers.lock")
    with _file_lock(sec_lock):
        doc = _load_json(sec_path, {})
        if not isinstance(doc, dict):
            doc = {}
        if args.clear:
            doc.pop(sid, None)
        else:
            pwd = str(args.password or "")
            if not pwd:
                raise SystemExit("ERROR: provide --password or --clear")
            entry = doc.get(sid) if isinstance(doc.get(sid), dict) else {}
            entry["password"] = pwd
            doc[sid] = entry
        _atomic_write_json(sec_path, doc, mode=0o600)
    print("OK local secret {} for server '{}' (gitignored, chmod 600)".format("cleared" if args.clear else "saved", sid))


def cmd_archive(args: argparse.Namespace) -> None:
    pdir = _resolve_project_dir(args.project)
    archive_dir = os.path.join(pdir, "archive")
    os.makedirs(archive_dir, exist_ok=True)
    moved_tl = 0
    moved_dec = 0

    with _project_lock(pdir):
        moved_tl = _archive_timeline_locked(pdir, keep=int(args.keep_timeline))

        ppath = os.path.join(pdir, "project.json")
        if os.path.isfile(ppath):
            pdoc = _load_json(ppath, {})
            all_dec = pdoc.get("decisions", [])
            open_dec = [d for d in all_dec if d.get("status") != "resolved"]
            resolved_dec = [d for d in all_dec if d.get("status") == "resolved"]
            keep_r = max(0, int(args.keep_resolved))
            if len(resolved_dec) > keep_r:
                to_arch = resolved_dec[:-keep_r] if keep_r > 0 else resolved_dec
                to_keep_r = resolved_dec[-keep_r:] if keep_r > 0 else []
                adpath = os.path.join(archive_dir, "decisions-archived.json")
                arch_data = _load_json(adpath, {"decisions": []})
                arch_data.setdefault("decisions", []).extend(to_arch)
                _atomic_write_json(adpath, arch_data)
                pdoc["decisions"] = open_dec + to_keep_r
                _atomic_write_json(ppath, pdoc)
                moved_dec = len(to_arch)

    print("OK archive complete: timeline={} decisions={}".format(moved_tl, moved_dec))


def cmd_validate(args: argparse.Namespace) -> None:
    ok = True
    warnings: List[str] = []
    for cfg in ("settings.json", "servers.json", "projects.json"):
        cpath = os.path.join(BASE_DIR, "config", cfg)
        try:
            with open(cpath, "r", encoding="utf-8") as fh:
                doc = json.load(fh)
            if cfg == "servers.json" and isinstance(doc, dict):
                for srv in doc.get("servers", []):
                    ssh = srv.get("ssh") if isinstance(srv, dict) else None
                    if isinstance(ssh, dict):
                        for forbidden in ("password", "private_key", "passphrase"):
                            if str(ssh.get(forbidden) or "").strip():
                                ok = False
                                print("FAIL config/servers.json ({}): forbidden secret field '{}' (store local-only passwords in gitignored config/.servers.secrets.json instead)".format(srv.get("id"), forbidden))
        except Exception as exc:
            ok = False
            print("FAIL config/{}: {}".format(cfg, exc))

    data_dir = "data"
    try:
        settings_doc = _load_json(os.path.join(BASE_DIR, "config", "settings.json"), {})
        if isinstance(settings_doc, dict) and settings_doc.get("data_dir"):
            data_dir = str(settings_doc["data_dir"])
    except Exception:
        pass
    data_root = data_dir if os.path.isabs(data_dir) else os.path.join(BASE_DIR, data_dir)
    tpath_global = os.path.join(data_root, "todos.json")
    if os.path.isfile(tpath_global):
        try:
            with open(tpath_global, "r", encoding="utf-8") as fh:
                json.load(fh)
        except Exception as exc:
            ok = False
            print("FAIL todos.json: {}".format(exc))

    try:
        projects_cfg = _load_json(os.path.join(BASE_DIR, "config", "projects.json"), {})
    except Exception:
        projects_cfg = {}
    target_ids = (
        [args.project]
        if args.project
        else [p["id"] for p in (projects_cfg.get("projects", []) if isinstance(projects_cfg, dict) else []) if isinstance(p, dict) and p.get("id")]
    )
    for pid in target_ids:
        try:
            pdir = _resolve_project_dir(pid)
        except Exception as exc:
            ok = False
            print("FAIL resolve {}: {}".format(pid, exc))
            continue
        for fname in ("project.json", "records.json"):
            fpath = os.path.join(pdir, fname)
            if not os.path.isfile(fpath):
                continue
            try:
                with open(fpath, "r", encoding="utf-8") as fh:
                    doc = json.load(fh)
            except Exception as exc:
                ok = False
                print("FAIL {}/{}: {}".format(pid, fname, exc))
                continue

            if fname == "records.json" and isinstance(doc, dict):
                for r in doc.get("rows", []):
                    if not isinstance(r, dict):
                        continue
                    rid = r.get("id", "?")
                    if not r.get("name") and not r.get("cells"):
                        warnings.append("{}/records {}: missing 'name'".format(pid, rid))
                    dt = str(r.get("date") or "").strip()
                    if dt and not re.match(r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}", dt):
                        warnings.append("{}/records {}: date '{}' missing HH:MM".format(pid, rid, dt))

        tpath = os.path.join(pdir, "timeline.jsonl")
        if os.path.isfile(tpath):
            with open(tpath, "r", encoding="utf-8") as fh:
                for idx, line in enumerate(fh, 1):
                    if not line.strip():
                        continue
                    try:
                        json.loads(line)
                    except Exception as exc:
                        ok = False
                        print("FAIL {}/timeline.jsonl line {}: {}".format(pid, idx, exc))

    for w in warnings:
        print("WARN {}".format(w))
    if not ok or (getattr(args, "strict", False) and warnings):
        raise SystemExit(1)
    print(
        "OK all checked V2 files valid ({} project(s){})".format(
            len(target_ids), ", {} warning(s)".format(len(warnings)) if warnings else ""
        )
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Research Board V2 CLI helper")
    sub = parser.add_subparsers(dest="domain", required=True)

    # init
    p_init = sub.add_parser("init")
    p_init.add_argument("-p", "--project", required=True)
    p_init.add_argument("--name", required=True)
    p_init.add_argument("--goal")
    p_init.add_argument("--stage")
    p_init.add_argument("--servers", help="comma-separated server IDs from config/servers.json")
    p_init.add_argument("--local-repo")
    p_init.add_argument("--remote-repo", help="path string or JSON dict {server_id: path}")
    p_init.add_argument("--env", help="Python/Conda activation string or JSON dict {server_id: cmd}")
    p_init.add_argument("--data-paths", help="path string, JSON array, or JSON dict {label: path}")
    p_init.add_argument("--docs", help="core doc path string or JSON array")
    p_init.set_defaults(func=cmd_init)

    # timeline
    p_tl = sub.add_parser("timeline")
    s_tl = p_tl.add_subparsers(dest="action", required=True)
    p_tl_add = s_tl.add_parser("add")
    p_tl_add.add_argument("-p", "--project", required=True)
    p_tl_add.add_argument("--by", default="")
    p_tl_add.add_argument("--text", required=True)
    p_tl_add.add_argument("--tags", help="comma-separated short tags")
    p_tl_add.add_argument("--ts")
    p_tl_add.set_defaults(func=cmd_timeline_add)

    # stage
    p_st = sub.add_parser("stage")
    p_st.add_argument("-p", "--project", required=True)
    p_st.add_argument("--stage")
    p_st.add_argument("--goal")
    p_st.add_argument("--local-repo")
    p_st.add_argument("--remote-repo", help="path string or JSON dict {server_id: path}")
    p_st.add_argument("--env", help="Python/Conda activation string or JSON dict {server_id: cmd}")
    p_st.add_argument("--data-paths", help="path string, JSON array, or JSON dict {label: path}")
    p_st.add_argument("--docs", help="core doc path string or JSON array")
    p_st.set_defaults(func=cmd_stage)

    # decision
    p_dec = sub.add_parser("decision")
    s_dec = p_dec.add_subparsers(dest="action", required=True)
    p_dec_add = s_dec.add_parser("add")
    p_dec_add.add_argument("-p", "--project", required=True)
    p_dec_add.add_argument("--json")
    p_dec_add.add_argument("--file")
    p_dec_add.set_defaults(func=cmd_decision_add)

    p_dec_res = s_dec.add_parser("resolve")
    p_dec_res.add_argument("-p", "--project", required=True)
    p_dec_res.add_argument("--id", required=True)
    p_dec_res.add_argument("--chosen", default="")
    p_dec_res.add_argument("--note")
    p_dec_res.set_defaults(func=cmd_decision_resolve)

    # roadmap
    p_rm = sub.add_parser("roadmap")
    s_rm = p_rm.add_subparsers(dest="action", required=True)
    p_rm_step = s_rm.add_parser("step")
    p_rm_step.add_argument("-p", "--project", required=True)
    p_rm_step.add_argument("--stage-index", type=int, required=True)
    p_rm_step.add_argument("--step-index", type=int)
    p_rm_step.add_argument("--status", required=True, choices=["done", "active", "todo"])
    p_rm_step.add_argument("--note")
    p_rm_step.set_defaults(func=cmd_roadmap_step)

    p_rm_set = s_rm.add_parser("set")
    p_rm_set.add_argument("-p", "--project", required=True)
    p_rm_set.add_argument("--json")
    p_rm_set.add_argument("--file")
    p_rm_set.set_defaults(func=cmd_roadmap_set)

    # record
    p_rec = sub.add_parser("record")
    s_rec = p_rec.add_subparsers(dest="action", required=True)
    p_rec_up = s_rec.add_parser("upsert")
    p_rec_up.add_argument("-p", "--project", required=True)
    p_rec_up.add_argument("--json")
    p_rec_up.add_argument("--file")
    p_rec_up.add_argument("--tab-label")
    p_rec_up.add_argument("--baseline-rule")
    p_rec_up.set_defaults(func=cmd_record_upsert)

    # archive
    p_arch = sub.add_parser("archive")
    p_arch.add_argument("-p", "--project", required=True)
    p_arch.add_argument("--keep-timeline", type=int, default=100)
    p_arch.add_argument("--keep-resolved", type=int, default=15)
    p_arch.set_defaults(func=cmd_archive)

    # server upsert (safe locked edit of config/servers.json)
    p_srv = sub.add_parser("server")
    s_srv = p_srv.add_subparsers(dest="action", required=True)
    p_srv_up = s_srv.add_parser("upsert")
    p_srv_up.add_argument("-s", "--server", required=True)
    p_srv_up.add_argument("--name", help="display name (GPU model only, e.g. 'RTX 3090', 'A800')")
    p_srv_up.add_argument("--ssh-host", help="optional ~/.ssh/config alias")
    p_srv_up.add_argument("--host", help="server IP or hostname")
    p_srv_up.add_argument("--port", type=int, help="SSH port (default 22)")
    p_srv_up.add_argument("--user", help="SSH login user")
    p_srv_up.add_argument("--auth", choices=["key", "password"])
    p_srv_up.add_argument("--key-path", help="local private key file path, e.g. ~/.ssh/id_ed25519")
    p_srv_up.add_argument("--proxy-jump", help="optional ProxyJump host")
    p_srv_up.add_argument("--password-hint", help="optional non-secret hint for password-auth server")
    p_srv_up.add_argument("--remote-board-dir", help="remote board dir, e.g. ~/.research_board")
    p_srv_up.add_argument("--work-dir", help="optional default working dir on server")
    p_srv_up.add_argument("--disks", help="comma-separated disk paths to monitor, e.g. '/data,/home'")
    p_srv_up.add_argument("--clear-mock", action="store_true", help="remove mock:true flag when switching to real server")
    p_srv_up.set_defaults(func=cmd_server_upsert)

    # secret (local-only gitignored password store for password-auth SSH)
    p_sec = sub.add_parser("secret")
    p_sec.add_argument("-s", "--server", required=True)
    p_sec.add_argument("--password")
    p_sec.add_argument("--clear", action="store_true")
    p_sec.set_defaults(func=cmd_secret)

    # validate
    p_val = sub.add_parser("validate")
    p_val.add_argument("-p", "--project")
    p_val.add_argument("--strict", action="store_true", help="exit 1 on style/length warnings too")
    p_val.set_defaults(func=cmd_validate)

    return parser


def main() -> None:
    parser = build_parser()
    args = parser.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
