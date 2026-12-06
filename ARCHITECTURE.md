# Research Board — 架构与协议速查（1 页）

> 供后续任意新 AI 对话在 Vibecoding 迭代前阅读，确保结构不走样、永不引入依赖债。

## 1. 铁律（迭代红线）
1. **绝对零第三方依赖**：100% Python 3.8+ 标准库（本机 Mac 系统默认 Python 3.9.6）+ 单文件纯静态 `index.html`，**严禁**引入 `pip` 包、`npm`、React/Vite 或 Docker。
2. **改前必做 Git 快照**：任何功能或视觉改动前，先在 `research-board/` 内 `git commit` 存档，改坏 5 秒回滚；改完后同步追加 2–3 行到 `CHANGELOG.md`。
3. **仅绑定 `127.0.0.1:9999`**，绝不对外暴露；**严禁**加入前端 `setInterval` 或后端常驻轮询（保持待机 `0.0%` CPU）。
4. **单向只读哲学**：浏览器勾选、补充备注、暂缓全部保存在 `localStorage`（键名带 `rb:<project_id>:dec:<id>` 前缀），零文件写回冲突。

## 2. 文件职责地图
- `config/settings.json`：端口(`9999`)、远端冷却(`15s`)、缓存节流(`60s`)、SSH 超时(`4s/8s`)。
- `config/servers.json`：多机 GPU 服务器清单（`ssh_host` 仅存 `~/.ssh/config` 别名，绝不存私钥；含 `remote_board_dir` 与磁盘分区阈值）。
- `config/projects.json`：多项目登记表（关联服务器列表、`archived`、`demo`、可选自定义 `board_dir` / `remote_board_dir`）。
- `server.py`：`ThreadingHTTPServer` 多线程本地服务。提供 `/`、`/api/local`（带 `mtime+size` 计算的 `ETag / 304` 与单模块坏 JSON 容错）、`/api/remote`（按需并发探针）、`/api/archive`（按需读归档）、`/api/log`（白名单校验的日志最后 100 行）。
- `remote_probe.py`：单次复合只读 SSH（`BatchMode=yes` + `ConnectTimeout=4` + 8s 硬超时）同时抓 `nvidia-smi` / `df` / `tmux ls` / `runs.jsonl`，实时核对 `running` 进程的 PID 与 `tmux` 存活（失联只读标橙 `interrupted`），节流落盘 `.cache/` 供离线回退；支持 `mock: true` 仿真模式。
- `board.py`：本机 AI 专用安全填表 CLI（`fcntl` 文件锁 + JSON 校验 + `tmp + os.replace` 原子写盘 + `timeline.jsonl` 纯追加 + `archive` 切分）。
- `run_track.py`：远端服务器单文件零依赖记账小壳（自包含单目录、4 级项目自动识别 `-p → .board_project → git根 → cwd`、起止 2 次写盘、`PYTHONUNBUFFERED=1`、`git_commit`/`git_dirty`、清洗 `\r` 进度条抓真实报错尾行，内置 `deploy` 一键 `scp` 分发）。
- `index.html`：单文件前端，按注释分为 5 大区：`CSS 主题与字体` / `状态与数据拉取` / `参数偏离与 Diff 引擎` / `视图渲染` / `交互与剪贴板`。
- `start.sh` / `stop.sh`：智能后台启停脚本（`.cache/server.pid`），自动唤起 Microsoft Edge。

## 3. 单项目数据协议（默认位于 `data/<project_id>/`）
| 文件 | 作用 | 核心约定 |
| :--- | :--- | :--- |
| `meta.json` | 概况、红线警示、基准 `protocol` | `protocol.rules[]` 定义 `{key, label, expected, severity(red/orange/yellow), required}`；`metric_directions` 指定指标优劣方向 |
| `decisions.json` | 待你决定卡片 | `urgency`: `now`/`stage`/`next`/`later`；`status`: `open`/`resolved`；`options[]` 简述 2–3 行，详推放 `rationale` |
| `roadmap.json` | 阶段与步骤树 | `stages[]` 含 `status(done/active/todo)`、`summary_metric`、`redline_alert`、`steps[]`（含 `decision_ref`） |
| `experiments.json` | 全量实验档案 | 每条含 `run_id`、`run_type(formal/smoke/debug)`、`metrics`、`config(model/hyperparams/data_eval)`、`repro`、`bad_cases` |
| `timeline.jsonl` | 只追加审计流水 | 每行 1 条 `{id, ts, actor, actor_type, kind, transition, text, meta}`，严禁重写旧行 |
| `archive/` | 历史归档 | `timeline-YYYY-MM.jsonl` 与 `decisions-archived.json`，AI 平时不读，网页按需拉取 |

## 4. 清理 Step 1 示例数据指引
验收满意进入 Step 2 接入真实项目后：
1. 在 `config/projects.json` 中删除带 `"demo": true` 的示例条目，写入你的真实项目；
2. 在 `config/servers.json` 中删除带 `"mock": true` 的仿真机，参考 `real_server_template` 填入真实 SSH 别名与远端目录；
3. 删除 `data/cs336-r1/`、`data/sdft-paper/`、`data/demo-archived/` 并做一次 Git 提交即可。
