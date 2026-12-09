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
     "decisions": [{ "id": "d1", "title": "≤24字直问", "urgency": "now|normal", "context": "可选，≤30字核心事实", "options": [{"key":"1","label":"≤16字方案","recommended":true,"cost":"可选，≤12字代价"}], "status": "open" }],
     "roadmap": [{ "title": "≤18字阶段名", "status": "done|active|todo", "steps": [{"text":"≤18字小步动作","status":"done|active|todo"}] }]
   }
   ```
   - `decisions` 精炼红线：仅在真正需要人类拍板分叉时写入；`title` ≤24 字直问、`context` 可选且 ≤30 字（只写关键数字或现状，标题说清可留空）、`options` 给 2–3 项且单行表达（`label` ≤16 字、`cost` 可选 ≤12 字，如 `约 2.5h · 零改动` / `0 算力`）。
   - `roadmap` 精炼红线：**3–6 个大阶段**，阶段名与每条小步均 ≤18 字直说动作；仅当前阶段（`active`）展开 **2–5 个关键小步**，已完成（`done`）可保留历史小步供点击回看，未开始（`todo`）留 1 行方向；**禁止**在路线里写实时 GPU/显存/tmux/耗时和 `d1`/`d2` 编号，也不写冗长 `note`。
2. **`timeline.jsonl`（必选，纯末尾追加）**：每行 1 条 `{"ts":"2026-12-07 20:00","text":"1句简明进展或实测结论"}`（`by`/`tags` 可省略；网页仅单行展示时间 + 事件，长事件自动折行）。读历史只读最后 15 行（`tail -n 15`），不读 `archive/`；通过 `board.py timeline add` 写入超过 120 条时自动静默归档最老记录（保留热文件 100 条、永不删数据）。
3. **`records.json`（按需，无实验记录可不建）**：存在且非空时网页自动显示「实验记录」Tab，表格固定为极简 4 列「`时间` ｜ `实验` ｜ `标签` ｜ `备注`」，全部详细指标收进抽屉与并排对比：
   - 顶层：`tab_label`（如 `"实验记录"`）、`rows[]`。
   - 每条 `row`：`id`、可选 `run_id`（与远端已完成记录对账消「待入表」）、`date`（`"YYYY-MM-DD HH:MM"`）、`name`（简短实验名）、`note`（1 句简明结论，≤24 字，用户在网页可改）、`metrics:{}`（自由键值对，记录本次实验全部指标如分数/loss/KL/显存/耗时等，展现在抽屉和并排对比）、`params:{}`（关键参数）、`command`、`server`、`log_path`、可选 `pinned:true`。
   - **标签约定**：`tag` 默认留空不填，完全留给用户在网页端自行输入关键词与选色。

## 2. 更新时机（仅 4 个节点，日常排错不刷屏）
1. **完成一小步**：更新 `project.json` 的 `stage`/`roadmap` + 追加 1 条 `timeline.jsonl`。
2. **收完关键实验或产出**：按需更新 `records.json`（`tag` 留空由用户在网页手打，指标放 `metrics`）+ 追加 1 条时间线。
3. **需人类拍板**：写入 `project.json` 的 `decisions`（`now`=红色紧急，`normal`=普通）；拍板后改为 `resolved` 并记 `chosen`/`resolution_note`。
4. **对话收尾前**：核对 `stage` 与 `updated_at`，确保无遗漏待决定。

## 3. `board.py` 常用命令（自带文件锁与原子写盘）
```bash
python3 board.py timeline add -p <pid> --text "完成单测 19/19"
python3 board.py stage -p <pid> --stage "S1-3 · 全量训练"
python3 board.py decision add -p <pid> --json '{"id":"d1","title":"...","urgency":"now","options":[...]}'
python3 board.py decision resolve -p <pid> --id d1 --chosen "1" --note "采用方案1"
python3 board.py roadmap step -p <pid> --stage-index 2 --step-index 1 --status done --note "完成"
python3 board.py record upsert -p <pid> --file /tmp/row.json
python3 board.py archive -p <pid> --keep-timeline 100 --keep-resolved 15
python3 board.py validate
```

## 4. 服务器 SSH 连接登记（`config/servers.json`）
首次连上新服务器并配好公钥免密后，可在 `config/servers.json` 对应服务器下写入 `ssh` 对象（网页 `SSH` 按钮会自动生成可直接交给任意 AI 会话连接的 JSON）：
```json
"ssh": { "host": "10.x.x.x", "port": 22, "user": "username", "auth": "key", "key_path": "~/.ssh/id_ed25519", "proxy_jump": "" }
```
- **安全铁律**：`key_path` 只填本机密钥文件路径，严禁写入私钥正文或明文密码；仅密码登录的机器将 `auth` 设为 `"password"`（可选加 `password_hint` 提示存放位置，不写密码明文）。
