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
from datetime import datetime
from typing import Any, Dict, Iterator, List, Optional

BASE_DIR = os.path.dirname(os.path.abspath(__file__))


def _load_json(path: str, default: Any) -> Any:
    if not os.path.isfile(path):
        return default
    with open(path, "r", encoding="utf-8") as fh:
        return json.load(fh)


def _atomic_write_json(path: str, obj: Any) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = "{}.tmp.{}".format(path, os.getpid())
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(obj, fh, ensure_ascii=False, indent=2)
        fh.write("\n")
    os.replace(tmp, path)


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
        _touch_project(pdoc)
        _atomic_write_json(ppath, pdoc)
    print("OK stage updated: {} ({})".format(args.project, pdoc["updated_at"]))


def cmd_decision_add(args: argparse.Namespace) -> None:
    pdir = _resolve_project_dir(args.project)
    item = _parse_json_arg(args.json, args.file)
    if not isinstance(item, dict):
        raise SystemExit("ERROR: decision payload must be a JSON object")
    for req in ("id", "title", "options"):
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
                item["chosen"] = args.chosen
                item["resolved_at"] = _now_str()
                if args.note:
                    item["resolution_note"] = args.note
                found = True
                break
        if not found:
            raise SystemExit("ERROR: decision '{}' not found".format(args.id))
        _touch_project(pdoc)
        _atomic_write_json(ppath, pdoc)
    print("OK decision resolved: {} -> {}".format(args.id, args.chosen))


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
        _touch_project(pdoc)
        _atomic_write_json(ppath, pdoc)
    print("OK roadmap updated: stage={} step={}".format(args.stage_index, args.step_index))


def cmd_record_upsert(args: argparse.Namespace) -> None:
    pdir = _resolve_project_dir(args.project)
    row = _parse_json_arg(args.json, args.file)
    if not isinstance(row, dict):
        raise SystemExit("ERROR: record row must be a JSON object")
    if not row.get("id") and not row.get("run_id"):
        raise SystemExit("ERROR: record row must include 'id' or 'run_id'")
    row.setdefault("id", row.get("run_id"))
    if not row.get("name") and not isinstance(row.get("cells"), dict):
        raise SystemExit("ERROR: record row must include 'name' (or legacy 'cells' dict)")
    if not row.get("date"):
        row["date"] = datetime.now().strftime("%Y-%m-%d %H:%M")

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
        _atomic_write_json(rpath, rdoc)
    print("OK record {}: {}".format("updated" if replaced else "added", row["id"]))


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
    for cfg in ("settings.json", "servers.json", "projects.json"):
        cpath = os.path.join(BASE_DIR, "config", cfg)
        try:
            with open(cpath, "r", encoding="utf-8") as fh:
                json.load(fh)
        except Exception as exc:
            ok = False
            print("FAIL config/{}: {}".format(cfg, exc))

    tpath_global = os.path.join(BASE_DIR, "data", "todos.json")
    if os.path.isfile(tpath_global):
        try:
            with open(tpath_global, "r", encoding="utf-8") as fh:
                json.load(fh)
        except Exception as exc:
            ok = False
            print("FAIL data/todos.json: {}".format(exc))

    projects_cfg = _load_json(os.path.join(BASE_DIR, "config", "projects.json"), {})
    target_ids = (
        [args.project]
        if args.project
        else [p["id"] for p in projects_cfg.get("projects", []) if p.get("id")]
    )
    for pid in target_ids:
        pdir = _resolve_project_dir(pid)
        for fname in ("project.json", "records.json"):
            fpath = os.path.join(pdir, fname)
            if not os.path.isfile(fpath):
                continue
            try:
                with open(fpath, "r", encoding="utf-8") as fh:
                    json.load(fh)
            except Exception as exc:
                ok = False
                print("FAIL {}/{}: {}".format(pid, fname, exc))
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
    if not ok:
        raise SystemExit(1)
    print("OK all checked V2 files valid ({} project(s))".format(len(target_ids)))


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Research Board V2 CLI helper")
    sub = parser.add_subparsers(dest="domain", required=True)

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
    p_dec_res.add_argument("--chosen", required=True)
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

    # validate
    p_val = sub.add_parser("validate")
    p_val.add_argument("-p", "--project")
    p_val.set_defaults(func=cmd_validate)

    return parser


def main() -> None:
    parser = build_parser()
    args = parser.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
