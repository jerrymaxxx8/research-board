# Research Board — 本机 AI 填表约定

看板根目录：本文件所在目录（工具：`python3 board.py`）。

## 1. 更新时机（仅在这 4 个里程碑更新，日常闲聊/排错不刷屏）
1. **完成一小步**：更新 `roadmap.json` 节点状态并填实测数字 + 追加 1 条 `timeline.jsonl`。
2. **准备开跑或收完实验**：录入/更新 `experiments.json`（务必核对并填全 `meta.json` 中 `protocol` 列出的必核参数，包括脚本默认值！），并补 1 条时间线。
3. **遇到设计/实验分叉需人类拍板**：写入 `decisions.json`（标紧迫度 `now/stage/next/later`、分类、阻塞步或默认兜底、选项限 2–3 行 + 量化代价；详细推导放 `rationale` 折叠区）。
4. **对话收尾前**：核对 `meta.json` 当前阶段与更新时间，补齐遗漏的时间线或新待决定。

## 2. 写入原则（防坏 JSON / 防污染上下文）
- **优先调用 `board.py`**（自带校验、文件锁与原子写盘），大批量整理时可直接改 JSON 但必须保持合法格式。
- **读历史只读尾部**：查看时间线只读最后 15 行（`tail -n 15 data/<project>/timeline.jsonl`），不读 `archive/`。
- **增量补录防重**：分析远端新实验时，按 `run_id` 比对 `experiments.json`，只补录未登记的新 `run_id`。
- **绝不删历史证据**：已拍板决策改 `"status": "resolved"` 并记录 `chosen` / `resolved_at`；旧数据用 `board.py archive` 归档。

## 3. 常用 `board.py` 命令速查
```bash
# 追加时间线（只末尾追加，绝不改旧行）
python3 board.py timeline add -p <project_id> --actor Claude --kind milestone --text "完成单测 19/19 通过" --meta '{"tmux":"bp_s1"}'

# 新增待决定（可传 JSON 文件或 --json 字符串）
python3 board.py decision add -p <project_id> --json '{"id":"h","title":"...","category":"超参","urgency":"stage","timing":"第4步前","options":[...]}'

# 标记决策已拍板
python3 board.py decision resolve -p <project_id> --id f --chosen "1" --note "采用每小步同步"

# 更新路线步骤与实测指标
python3 board.py roadmap step -p <project_id> --stage 2d-2 --step ③ --status done --metric "峰值 14.8 GiB"

# 录入或按 run_id 更新实验全量档案
python3 board.py experiment upsert -p <project_id> --file /tmp/exp.json

# 更新项目当前阶段与红线警示
python3 board.py meta update -p <project_id> --stage "2d-2 ④" --desc "全局 token loss 平均" --by Claude

# 一键归档过长的旧时间线与旧已定决策（保留热数据短小）
python3 board.py archive -p <project_id> --keep-timeline 120 --keep-resolved 15
```
