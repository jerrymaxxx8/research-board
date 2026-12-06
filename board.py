#!/usr/bin/env python3
"""Safe CLI helper for local AI agents to update Research Board state files.

Features:
- 100% Python 3.8+ standard library.
- fcntl file locking to prevent concurrent multi-terminal write races.
- Atomic write (tmp + os.replace) for JSON; pure append for timeline.jsonl.
- Schema validation and archive splitting to keep active files tiny.
"""
from __future__ import annotations

import argparse
import contextlib
import fcntl
import json
import os
import sys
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
            custom = proj.get("board_dir")
            if custom:
                return os.path.expanduser(custom)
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


def _parse_json_arg(json_str: Optional[str], file_path: Optional[str]) -> Dict[str, Any]:
    if file_path:
        with open(os.path.expanduser(file_path), "r", encoding="utf-8") as fh:
            data = json.load(fh)
    elif json_str:
        data = json.loads(json_str)
    else:
        raise SystemExit("ERROR: must provide --json or --file")
    if not isinstance(data, dict):
        raise SystemExit("ERROR: payload must be a JSON object")
    return data


def _now_str() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M")


# ----------------------------------------------------------------------
# Subcommand handlers
# ----------------------------------------------------------------------
def cmd_timeline_add(args: argparse.Namespace) -> None:
    pdir = _resolve_project_dir(args.project)
    meta_obj: Dict[str, Any] = {}
    if args.meta:
        meta_obj = json.loads(args.meta)
        if not isinstance(meta_obj, dict):
            raise SystemExit("ERROR: --meta must be a JSON object")

    actor_type = args.actor_type
    if not actor_type:
        actor_type = "user" if args.actor in ("用户", "我", "user") else "ai"

    entry = {
        "id": "tl-{}".format(datetime.now().strftime("%Y%m%d%H%M%S")),
        "ts": args.ts or _now_str(),
        "actor": args.actor,
        "actor_type": actor_type,
        "kind": args.kind,
        "transition": args.transition or None,
        "text": args.text,
        "meta": meta_obj,
    }
    tpath = os.path.join(pdir, "timeline.jsonl")
    with _project_lock(pdir):
        with open(tpath, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry, ensure_ascii=False) + "\n")
    print("OK timeline added: {} ({})".format(entry["id"], entry["ts"]))


def cmd_decision_add(args: argparse.Namespace) -> None:
    pdir = _resolve_project_dir(args.project)
    item = _parse_json_arg(args.json, args.file)
    for req in ("id", "title", "options"):
        if req not in item or not item[req]:
            raise SystemExit("ERROR: decision missing required field '{}'".format(req))
    item.setdefault("category", "架构")
    item.setdefault("urgency", "stage")
    if item["urgency"] not in ("now", "stage", "next", "later"):
        raise SystemExit("ERROR: urgency must be one of now/stage/next/later")
    item.setdefault("timing", "")
    item.setdefault("status", "open")
    item.setdefault("created_at", _now_str())

    dpath = os.path.join(pdir, "decisions.json")
    with _project_lock(pdir):
        data = _load_json(dpath, {"decisions": []})
        decisions = data.setdefault("decisions", [])
        replaced = False
        for idx, existing in enumerate(decisions):
            if existing.get("id") == item["id"]:
                decisions[idx] = item
                replaced = True
                break
        if not replaced:
            decisions.append(item)
        _atomic_write_json(dpath, data)
    print("OK decision {}: {}".format("updated" if replaced else "added", item["id"]))


def cmd_decision_resolve(args: argparse.Namespace) -> None:
    pdir = _resolve_project_dir(args.project)
    dpath = os.path.join(pdir, "decisions.json")
    with _project_lock(pdir):
        data = _load_json(dpath, {"decisions": []})
        found = False
        for item in data.get("decisions", []):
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
        _atomic_write_json(dpath, data)
    print("OK decision resolved: {} -> {}".format(args.id, args.chosen))


def cmd_roadmap_step(args: argparse.Namespace) -> None:
    pdir = _resolve_project_dir(args.project)
    rpath = os.path.join(pdir, "roadmap.json")
    with _project_lock(pdir):
        data = _load_json(rpath, {"stages": []})
        stage_obj = None
        for st in data.get("stages", []):
            if st.get("id") == args.stage:
                stage_obj = st
                break
        if stage_obj is None:
            raise SystemExit("ERROR: stage '{}' not found".format(args.stage))

        if args.step:
            step_obj = None
            for sp in stage_obj.get("steps", []):
                if sp.get("id") == args.step:
                    step_obj = sp
                    break
            if step_obj is None:
                raise SystemExit("ERROR: step '{}' not found in stage '{}'".format(args.step, args.stage))
            step_obj["status"] = args.status
            if args.metric is not None:
                step_obj["metric"] = args.metric
            if args.date is not None:
                step_obj["date"] = args.date
            elif args.status == "done" and not step_obj.get("date"):
                step_obj["date"] = datetime.now().strftime("%m-%d")
            if args.decision_ref is not None:
                step_obj["decision_ref"] = args.decision_ref or None
        else:
            stage_obj["status"] = args.status
            if args.metric is not None:
                stage_obj["summary_metric"] = args.metric
            if args.date is not None:
                stage_obj["date"] = args.date
        _atomic_write_json(rpath, data)
    print("OK roadmap updated: {} {}".format(args.stage, args.step or "(stage)"))


def cmd_experiment_upsert(args: argparse.Namespace) -> None:
    pdir = _resolve_project_dir(args.project)
    item = _parse_json_arg(args.json, args.file)
    if not item.get("id") and not item.get("run_id"):
        raise SystemExit("ERROR: experiment must include 'id' or 'run_id'")
    item.setdefault("id", item.get("run_id"))
    item.setdefault("name", item["id"])
    item.setdefault("run_type", "formal")
    item.setdefault("status", "done")
    item.setdefault("date", _now_str())
    item.setdefault("metrics", {})
    item.setdefault("config", {})
    item.setdefault("repro", {})

    epath = os.path.join(pdir, "experiments.json")
    with _project_lock(pdir):
        data = _load_json(epath, {"experiments": []})
        exps = data.setdefault("experiments", [])
        replaced = False
        for idx, existing in enumerate(exps):
            same_run = item.get("run_id") and existing.get("run_id") == item.get("run_id")
            same_id = existing.get("id") == item.get("id")
            if same_run or same_id:
                exps[idx] = item
                replaced = True
                break
        if not replaced:
            exps.insert(0, item)
        _atomic_write_json(epath, data)
    print("OK experiment {}: {}".format("updated" if replaced else "added", item["id"]))


def cmd_meta_update(args: argparse.Namespace) -> None:
    pdir = _resolve_project_dir(args.project)
    mpath = os.path.join(pdir, "meta.json")
    with _project_lock(pdir):
        data = _load_json(mpath, {})
        if args.stage is not None:
            data["current_stage"] = args.stage
        if args.desc is not None:
            data["current_stage_desc"] = args.desc
        if args.by is not None:
            data["updated_by"] = args.by
        if args.goal is not None:
            data["goal"] = args.goal
        if args.clear_alerts:
            data["alerts"] = []
        if args.add_alert:
            level, text = args.add_alert
            data.setdefault("alerts", []).append({"level": level, "text": text})
        data["updated_at"] = _now_str()
        _atomic_write_json(mpath, data)
    print("OK meta updated: {} ({})".format(args.project, data["updated_at"]))


def cmd_archive(args: argparse.Namespace) -> None:
    pdir = _resolve_project_dir(args.project)
    archive_dir = os.path.join(pdir, "archive")
    os.makedirs(archive_dir, exist_ok=True)
    moved_tl = 0
    moved_dec = 0

    with _project_lock(pdir):
        # 1. Archive older timeline entries into archive/timeline-YYYY-MM.jsonl
        tpath = os.path.join(pdir, "timeline.jsonl")
        if os.path.isfile(tpath):
            with open(tpath, "r", encoding="utf-8") as fh:
                lines = [ln for ln in fh.read().splitlines() if ln.strip()]
            keep = max(10, int(args.keep_timeline))
            if len(lines) > keep:
                to_archive = lines[:-keep]
                to_keep = lines[-keep:]
                buckets: Dict[str, List[str]] = {}
                for ln in to_archive:
                    month = "legacy"
                    try:
                        obj = json.loads(ln)
                        ts = str(obj.get("ts", ""))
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
                moved_tl = len(to_archive)

        # 2. Archive older resolved decisions
        dpath = os.path.join(pdir, "decisions.json")
        if os.path.isfile(dpath):
            ddata = _load_json(dpath, {"decisions": []})
            all_dec = ddata.get("decisions", [])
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
                ddata["decisions"] = open_dec + to_keep_r
                _atomic_write_json(dpath, ddata)
                moved_dec = len(to_arch)

    print("OK archive complete: timeline={} decisions={}".format(moved_tl, moved_dec))


def cmd_validate(args: argparse.Namespace) -> None:
    projects_cfg = _load_json(os.path.join(BASE_DIR, "config", "projects.json"), {})
    target_ids = (
        [args.project]
        if args.project
        else [p["id"] for p in projects_cfg.get("projects", []) if p.get("id")]
    )
    ok = True
    for pid in target_ids:
        pdir = _resolve_project_dir(pid)
        for fname in ("meta.json", "decisions.json", "roadmap.json", "experiments.json"):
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
    print("OK all checked files valid ({} project(s))".format(len(target_ids)))


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Research Board safe CLI helper")
    sub = parser.add_subparsers(dest="domain", required=True)

    # timeline
    p_tl = sub.add_parser("timeline")
    s_tl = p_tl.add_subparsers(dest="action", required=True)
    p_tl_add = s_tl.add_parser("add")
    p_tl_add.add_argument("-p", "--project", required=True)
    p_tl_add.add_argument("--actor", required=True)
    p_tl_add.add_argument("--actor-type", choices=["user", "ai", "system"])
    p_tl_add.add_argument("--kind", default="milestone", choices=["decision", "milestone", "experiment", "note"])
    p_tl_add.add_argument("--transition")
    p_tl_add.add_argument("--text", required=True)
    p_tl_add.add_argument("--meta")
    p_tl_add.add_argument("--ts")
    p_tl_add.set_defaults(func=cmd_timeline_add)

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
    p_rm_step.add_argument("--stage", required=True)
    p_rm_step.add_argument("--step")
    p_rm_step.add_argument("--status", required=True, choices=["done", "active", "todo"])
    p_rm_step.add_argument("--metric")
    p_rm_step.add_argument("--date")
    p_rm_step.add_argument("--decision-ref")
    p_rm_step.set_defaults(func=cmd_roadmap_step)

    # experiment
    p_exp = sub.add_parser("experiment")
    s_exp = p_exp.add_subparsers(dest="action", required=True)
    p_exp_up = s_exp.add_parser("upsert")
    p_exp_up.add_argument("-p", "--project", required=True)
    p_exp_up.add_argument("--json")
    p_exp_up.add_argument("--file")
    p_exp_up.set_defaults(func=cmd_experiment_upsert)

    # meta
    p_meta = sub.add_parser("meta")
    s_meta = p_meta.add_subparsers(dest="action", required=True)
    p_meta_up = s_meta.add_parser("update")
    p_meta_up.add_argument("-p", "--project", required=True)
    p_meta_up.add_argument("--stage")
    p_meta_up.add_argument("--desc")
    p_meta_up.add_argument("--by")
    p_meta_up.add_argument("--goal")
    p_meta_up.add_argument("--add-alert", nargs=2, metavar=("LEVEL", "TEXT"))
    p_meta_up.add_argument("--clear-alerts", action="store_true")
    p_meta_up.set_defaults(func=cmd_meta_update)

    # archive
    p_arch = sub.add_parser("archive")
    p_arch.add_argument("-p", "--project", required=True)
    p_arch.add_argument("--keep-timeline", type=int, default=120)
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
