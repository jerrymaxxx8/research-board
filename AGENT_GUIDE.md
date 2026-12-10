# Research Board 协作说明

> 适用于所有科研 / 工程 / 写作项目。读写看板数据前先快速扫一眼本页，保持**高信噪比**与**安全写盘**即可。
> 看板根目录：本文件所在目录（CLI：`python3 board.py`）。

## 一、5 条硬边界（关系到程序正确性与安全）
1. **统一通过 `board.py` 写盘，改完跑 `python3 board.py validate`**（自带文件锁、原子替换和自动归档，勿直接手改 JSON）。
2. **密码与密钥分治**：`config/servers.json` **严禁**出现明文密码或私钥；若服务器只能密码登录，用 `board.py secret -s <sid> --password "..."` 存到 `config/.servers.secrets.json`（`chmod 600`）。
3. **实验记录联动与分工**：补录时 `run_id` 必须与远端原样一致（看板靠它自动消掉「待入表」）；`tag` 留空，由用户在网页端自行打标。
4. **远端跑卡习惯**：启动前先核对空卡与剩余磁盘（≤50G 先提醒用户）；在 `tmux` 里直接运行 `python3 <远端看板目录>/run_track.py -p <pid> --name <短语义名> -- <命令>`（非交互 SSH 不要依赖 `rr` 别名；除非用户说只跑不记，默认记录）。
5. **异常处理边界**：遇到报错、OOM 或意外掉点先向用户汇报并给建议，不擅自改代码或重跑。

## 二、写作与协作原则（放手判断，保持精炼）
- **紧凑展示意识**：看板是深色一屏卡片与紧凑表格布局，路线标题/小步、决策标题/选项和实验 `name`/`note` 以单行一眼扫完为准，长段分析放对话或 `metrics`/`params`，避免大段文字撑破界面。
- **何时更新看板**：只在有实质进展时更新——启停/收完实验、推进路线阶段或小步、遇到需要用户拍板的分叉、阶段性收尾；日常问答和小修改不刷屏。
- **接入新项目 / 新服务器**：缺信息先问用户，不猜；用 `board.py init` 登记背景字段（`local_repo` / `remote_repo` / `env` / `data_paths` / `docs` / `servers`，供「复制上下文」给新会话；其中 `servers` 会同步到网页端关联列表，`remote_repo` 也会用于「服务器资源」页识别你未走 `run_track` 的 GPU 进程）。关联服务器先检查 `remote_board_dir`：新服务器如未配置路径先问用户建在哪个目录，再执行 `python3 run_track.py --deploy-server <sid> --remote-dir <路径>`（自动远端建目录、传脚本并同步写回本机 `config/servers.json`；注：该一键命令走免密公钥，纯密码机需手动/协助上传或先配免密）；首次部署服务器时顺手检查远端 shell 配置（如 `~/.bashrc`），若尚未设置 `rr` 且无命令冲突，写入 `alias rr='python3 <远端看板目录>/run_track.py'` 方便用户手动跑卡（如有冲突先告知）；优先配 SSH 免密公钥以便看板自动探卡，并在远端项目根目录写一行 `.board_project`（内容 `<pid>`）。接入完成后，按 `AI_SNIPPET.md` 在当前具体项目根目录维护 `AGENTS.md`（已含 `Research Board` 段则跳过不重复追加；无则新建）与首行 `@AGENTS.md` 的 `CLAUDE.md`（已有且已引入则跳过），让后续新会话自动记住看板。
- **补录实验**：结合 `log_path` 和项目自带的评测输出（eval JSON / CSV / summary 等）一起看；`date` 填服务器结束时间（`YYYY-MM-DD HH:MM`，无远端时间时用当前时间），`duration` 填实验从开始到结束（无论正常结束或报错）的运行耗时（统一用紧凑 `dhm`，如 `1d2h15m`、`1h27m`、`11m`、`0m`）；`name` 起一眼看懂的中文短名，`note` 简明写核心结论（尽量带相对置顶基线的变化）；`metrics` 和 `params` 自主筛选并抓全真正有价值的信号，过滤无意义的框架默认噪音，若项目已有同类或置顶实验尽量沿用已有的字段名和口径以便横向对比（有新指标/新变量按需补充）。失败实验只录有信息量的（如显存上限、配置缺陷），手误或环境抖动记时间线或忽略即可。
- **待你决定**：遇到需要用户拍板的重要节点（占卡排优先级、改动评测口径、方法/路线分叉、删改重要数据或权重）时写入 `decisions`；卡住主线或急需拍板才标 `urgency:"now"`，给出简明背景和 2–3 个带代价对比的方案（标一个推荐）。
- **路线与时间线**：`roadmap` 滚动维护，**每次只规划眼前 1–2 个阶段**（每个阶段配几个清晰可验收的小任务点，不硬编遥远的未来阶段，不写零碎改代码细节，也不塞实时 GPU/显存/tmux/耗时或内部编号），做完再往后接新阶段、方向变了随时改；`timeline.jsonl` 只记里程碑（一句话带关键数字，翻历史看末尾几十条即可，不必读 `archive/`）。
- **纯写作 / 调研项目**：不绑 `servers`，默认不建 `records.json`（网页会自动隐藏实验表）；确需追踪稿件或产物批次时，按需 `record upsert --tab-label "产物记录"`。

## 三、JSON 示例 & `board.py` 速查
```json
// /tmp/row.json（字段按项目灵活增减，tag 留空）
{"id":"s1-kl02","run_id":"20261207_0815_s1_kl02_full","date":"2026-12-07 09:42","duration":"1h27m","name":"S1 KL=0.2 正式版","note":"DCD 74.8% (+6.6%)，KL 稳降 0.42。","metrics":{"DCD 得分":"74.8% (+6.6)","KL":"0.42","显存":"9.8G"},"params":{"model":"Qwen2.5-7B","dataset":"dev40","kl":"0.2","lr":"2e-5","seed":"42","dtype":"bf16","git":"a1b2c3d"},"server":"gpu-a800","command":"bash run_s1.sh --kl 0.2 --seed 42","log_path":"/data/me/research_board/sdft-paper/logs/20261207_0815_s1_kl02_full.log"}
// /tmp/dec.json（id 可省略，board.py 会自动生成唯一 dN，避免撞号覆盖）
{"title":"下一组消融先测 KL 还是输入格式？","urgency":"now","context":"smoke KL 降至 0.42，A800 有 2 张空卡。","options":[{"key":"1","label":"先跑 KL 消融 (0.1/0.2/0.5)","recommended":true,"cost":"约 2.5h · 零改动"},{"key":"2","label":"先跑输入格式消融 (仅文章)","recommended":false,"cost":"约 3h · 改脚本"}]}
// /tmp/roadmap.json（每次规划眼前 1–2 个阶段，每阶段配几个小任务点）
[{"title":"S1-2 dev40 全量训练与评测","status":"active","steps":[{"text":"启动 dev40 全量训练","status":"done"},{"text":"完成 40 篇评测打分","status":"active"},{"text":"核对结果决定是否入主表","status":"todo"}]},{"title":"S1-3 消融实验与论文出表","status":"todo","steps":[{"text":"完成 KL 系数消融 (0.1/0.2/0.5)","status":"todo"},{"text":"汇总对比结果出主表","status":"todo"}]}]
```
```bash
python3 board.py init -p <pid> --name "..." --goal "..." --servers "gpu-3090" --local-repo "..." --remote-repo '{"gpu-3090":"..."}' --env "conda activate ..." --data-paths '{"dataset":"...","model":"..."}'
python3 board.py server upsert -s <sid> --name "RTX 3090" --host 10.x.x.x --port 22 --user me --auth key --key-path ~/.ssh/id_ed25519 --remote-board-dir ~/.research_board --disks "/data,/home"
python3 run_track.py --deploy-server <sid> [--remote-dir <路径>]  # 免密一键部署并同步 remote_board_dir 回本机配置
python3 board.py secret -s <sid> --password "..."   # 仅写 gitignored config/.servers.secrets.json (600)
python3 board.py stage -p <pid> --stage "..." --env "..." --data-paths "..." --docs "..."
python3 board.py roadmap set -p <pid> --file /tmp/roadmap.json
python3 board.py roadmap step -p <pid> --stage-index 1 --step-index 0 --status done
python3 board.py decision add -p <pid> --file /tmp/dec.json
python3 board.py decision resolve -p <pid> --id d3 --chosen "1" --note "先跑 KL 消融"
python3 board.py record upsert -p <pid> --file /tmp/row.json
python3 board.py timeline add -p <pid> --text "..."
python3 board.py validate
```
