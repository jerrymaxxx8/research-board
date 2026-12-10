# Research Board V2 — 架构与协议速览

> 后续迭代前先读本页，严守 **100% Python 3.8+ 标准库 + 单静态 `index.html` + 零后台轮询 + 仅监听 `127.0.0.1`** 红线。

## 一、目录与职责
```text
research-board/
├── config/
│   ├── settings.json        # 端口(9999)、host(127.0.0.1)、远端冷却(30s)、SSH 超时
│   ├── servers.json         # 多机 SSH 别名/直连参数、disks（监控路径 + 50G 红警阈值）
│   ├── .servers.secrets.json # 可选（已 .gitignore，chmod 600）：本机密码登录服务器私密密码，运行时合并
│   └── projects.json        # 多项目顺序、archived 状态、关联 servers（侧栏及项目页「关联服务器」直接写回）
├── data/
│   ├── todos.json           # 全局待办清单（网页直写，与项目 AI 数据彻底隔离）
│   └── <project_id>/
│       ├── project.json     # 必选：title/goal/stage/decisions/roadmap + 隐式 local_repo/remote_repo/env/data_paths/docs
│       ├── timeline.jsonl   # 必选：纯末尾追加流水（ts / text / 可选 pinned）
│       ├── records.json     # 按需：通用 4 列（时间/实验/标签/备注）+ metrics/params 抽屉与最多 5 条并排对比
│       └── archive/         # 按需：timeline-YYYY-MM.jsonl / decisions-archived.json
├── assets/                  # Web App 图标（favicon.png / icon-192.png / icon-512.png）
├── manifest.json            # Edge / Chrome 独立 Web App 清单
├── .cache/                  # server.pid / server.log / remote_*.json（进 .gitignore）
├── server.py                # 标准库 ThreadingHTTPServer（ETag 304 + 原子写接口 + 日志白名单）
├── remote_probe.py          # 单次复合 SSH（whoami/$HOME/GPU/cwd/ps/df/tmux/runs.jsonl）+ 零写盘缓存
├── board.py                 # AI 安全填表 CLI（init / server upsert / secret / stage / roadmap / decision / record / timeline / archive / validate）
├── run_track.py             # 远端零依赖实验记账壳（支持 --deploy-server 一键免密部署，仅写启停 2 次）
├── index.html               # 单文件前端（零定时器、无 backdrop-filter / 无 sticky / 无动画）
├── start.sh / stop.sh       # 智能启停脚本
├── AGENT_GUIDE.md           # 给任意 AI 会话的 ≤100 行通用协作与填表 SOP
├── AI_SNIPPET.md            # 极短外挂引用片段（可按需贴入 Claude Code / Cursor / Codex）
└── CHANGELOG.md             # 看板工具自身版本演进记录
```

## 二、HTTP 接口一览
- `GET /`：返回单文件 `index.html`
- `GET /api/health`：返回服务状态与版本号
- `GET /api/local`：按 `APP_VERSION` + `os.stat()` 指纹返回 `ETag`；未变动返回 `304 Not Modified`；返回配置、全部项目 V2 数据与 `todos`
- `GET /api/remote?scope=global|project&project_id=<id>&server_id=<sid>&force=0|1`：按需并发探测远端（带 30s 冷却）
- `GET /api/todos` / `POST /api/todos`：原子读写 `data/todos.json`
- `POST /api/projects/manage`：侧栏项目调序（`top`/`up`/`down`）、归档/恢复（`archive`）、重命名（`rename`，同步改 `project.json` 标题但不动底层 `id`）
- `POST /api/projects/step`：单项目路线小步骤直接打勾/取消，带 `.board.lock` 原子写回 `project.json`
- `POST /api/projects/decision`：待你决定标记「已决定」或从历史「恢复」，原子写回 `project.json`（及归档）
- `POST /api/records/pin` / `POST /api/records/update`：实验记录置顶、标签自定义与备注行内编辑，原子写回 `records.json`
- `POST /api/timeline/mark`：时间线原地突出标记（不改排序），原子写回活跃或归档 `timeline*.jsonl`
- `POST /api/servers/disks`：行内修改单台服务器磁盘监控路径，原子写回 `config/servers.json`
- `POST /api/servers/save` / `POST /api/servers/delete`：网页端新增、编辑与删除服务器配置（密码单独写入 `0600` 的 `.servers.secrets.json`，删除时同步清理项目关联与缓存）
- `POST /api/projects/servers`：项目页绑定或解绑关联服务器，原子写回 `config/projects.json`
- `GET /api/archive?project_id=<id>&type=timeline|decisions`：按需读归档（时间线按月升序拼接保证倒序展示正确）
- `GET /api/log?project_id=<id>&server=<sid>&log_path=<path>&lines=100`：白名单校验后按需现拉最后 N 行日志

## 三、统一六态语义色
- 🟢 **绿色**：我们的实验正常运行中 / 推荐选项 / 置顶与时间线突出高亮
- 🔴 **红色**：我们的实验异常失败 / 紧急决定 / 磁盘 ≤50G 红警 / 逾期与重要待办
- 🟡 **黄色**：他人占用的 GPU
- 🔵 **蓝色**：远端已完成、尚未录入实验表的「待入表」实验
- 🟣 **紫色**：服务器未连接 / 离线缓存态
- ⚪ **灰色 / 静默**：空闲 GPU / 默认自定义实验标签 / 无异常静默项目
