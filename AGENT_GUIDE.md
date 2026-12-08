# Research Board V2 — 本机 AI 极简填表规范

看板根目录：本文件所在目录（CLI：`python3 board.py`）。

## 1. 每个项目仅「2 必选 + 1 按需」文件
目录：`data/<project_id>/`（先在 `config/projects.json` 登记 `id`、`name`、`servers`、`archived`）：
1. **`project.json`（必选，~40 行核心快照）**：
   ```json
   {
     "title": "项目显示名",
     "goal": "1 句核心目标或评测口径",
     "stage": "当前一步简述",
     "updated_at": "2026-12-07 20:00",
     "decisions": [{ "id": "d1", "title": "...", "urgency": "now|normal", "timing": "...", "context": "1–2句背景", "options": [{"key":"1","label":"...","recommended":true,"cost":"..."}], "status": "open" }],
     "roadmap": [{ "title": "阶段名", "status": "done|active|todo", "note": "日期或实测短句", "steps": [{"text":"...","status":"done|active|todo","note":"..."}] }]
   }
   ```
   - `roadmap` 粒度约定：**3–6 个大阶段**；已完成阶段（`done`）默认折 1 行（可保留 2–3 条 `steps` 供点击回看）；仅当前阶段（`active`）展开 **2–5 个关键小步**；未开始阶段（`todo`）留 1 行方向即可，不写流水账。
2. **`timeline.jsonl`（必选，纯末尾追加）**：每行 1 条 `{"ts":"2026-12-07 20:00","by":"Claude","text":"做了什么与实测结果","tags":["可选短标"]}`。读历史只读最后 15 行（`tail -n 15`），不读 `archive/`；通过 `board.py timeline add` 写入超过 120 条时自动静默归档最老记录（保留热文件 100 条、永不删数据）。
3. **`records.json`（按需，无表格可不建）**：存在时网页自动显示「记录表」Tab，无则自动隐藏。字段：`tab_label`、`baseline_rule`（1 句纯文本口径）、`columns`（自由 3–6 列）、`rows[]`（`id`、`cells`、可选 `pinned:true` 置顶常驻、`tag:{level,text}`、`note`、扁平 `params:{}`、`command`、`server`、`log_path`）。

## 2. 更新时机（仅 4 个节点，日常排错不刷屏）
1. **完成一小步**：更新 `project.json` 的 `stage`/`roadmap` + 追加 1 条 `timeline.jsonl`。
2. **收完关键实验或产出**：按需更新 `records.json`（有参数偏离/试跑直接打红/橙 `tag`）+ 追加 1 条时间线。
3. **需人类拍板**：写入 `project.json` 的 `decisions`（`now`=红色急定，`normal`=普通）；拍板后改为 `resolved` 并记 `chosen`/`resolution_note`。
4. **对话收尾前**：核对 `stage` 与 `updated_at`，确保无遗漏待决定。

## 3. `board.py` 常用命令（自带文件锁与原子写盘）
```bash
python3 board.py timeline add -p <pid> --by Claude --text "完成单测 19/19" --tags "单测,s1"
python3 board.py stage -p <pid> --stage "S1-3 · 全量训练"
python3 board.py decision add -p <pid> --json '{"id":"d1","title":"...","urgency":"now","options":[...]}'
python3 board.py decision resolve -p <pid> --id d1 --chosen "1" --note "采用方案1"
python3 board.py roadmap step -p <pid> --stage-index 2 --step-index 1 --status done --note "完成"
python3 board.py record upsert -p <pid> --file /tmp/row.json
python3 board.py archive -p <pid> --keep-timeline 100 --keep-resolved 15
python3 board.py validate
```
