# Research Board V2 — 架构与协议速览

> 后续迭代前先读本页，严守 **100% Python 3.8+ 标准库 + 单静态 `index.html` + 零后台轮询 + 仅监听 `127.0.0.1`** 红线。

## 一、目录与职责
```text
research-board/
├── config/
│   ├── settings.json        # 端口(9999)、host(127.0.0.1)、冷却(15s)
│   ├── servers.json         # 多机 SSH 别名、disks（primary 主盘 + 警戒盘阈值）
│   └── projects.json        # 多项目顺序、archived 状态、关联 servers（侧栏操作直接写回）
├── data/
│   ├── todos.json           # 全局待办清单（网页直写，与项目 AI 数据彻底隔离）
│   └── <project_id>/
│       ├── project.json     # 必选：title / goal / stage / updated_at / decisions / roadmap
│       ├── timeline.jsonl   # 必选：纯末尾追加流水（ts / by / text / 可选 tags）
│       ├── records.json     # 按需：自由列记录表 + 扁平 params + AI 短警示标（无则隐藏 Tab）
│       └── archive/         # 按需：timeline-YYYY-MM.jsonl / decisions-archived.json
├── .cache/                  # server.pid / server.log / remote_*.json（进 .gitignore）
├── server.py                # 标准库 ThreadingHTTPServer（ETag 304 + 原子写接口 + 日志白名单）
├── remote_probe.py          # 单次复合 SSH（whoami/CPU%/GPU三态/df/tmux/runs.jsonl）+ 零写盘缓存
├── board.py                 # AI 安全填表 CLI（fcntl 锁 + 原子替换 + 归档 + 校验）
├── run_track.py             # 远端零依赖实验记账壳（不变，仅写启停 2 次）
├── index.html               # 单文件前端（零定时器、无 backdrop-filter / 无 sticky）
├── start.sh / stop.sh       # 智能启停脚本
└── AGENT_GUIDE.md           # 给本机 AI 的极简填表规范（≤40 行）
```

## 二、HTTP 接口一览
- `GET /`：返回单文件 `index.html`
- `GET /api/health`：返回服务状态与版本号
- `GET /api/local`：按 `os.stat()` 指纹返回 `ETag`；未变动返回 `304 Not Modified`；返回配置、全部项目 V2 数据与 `todos`
- `GET /api/remote?scope=global|project&project_id=<id>&force=0|1`：按需并发探测远端（带 15s 冷却）
- `GET /api/todos` / `POST /api/todos`：原子读写 `data/todos.json`
- `POST /api/projects/manage`：侧栏项目调序（`top`/`up`/`down`）、归档/恢复（`archive`）、重命名（`rename`，同步改 `project.json` 标题但不动底层 `id`）
- `POST /api/projects/step`：单项目路线小步骤直接打勾/取消，带 `.board.lock` 原子写回 `project.json`
- `POST /api/records/pin`：单项目记录表行置顶/取消置顶，带 `.board.lock` 原子写回 `records.json`
- `GET /api/archive?project_id=<id>&type=timeline|decisions`：按需读归档
- `GET /api/log?project_id=<id>&server=<sid>&log_path=<path>&lines=100`：白名单校验后按需现拉最后 N 行日志

## 三、统一四态语义色
- 🟢 **绿色**：我们的实验正常运行中 / 我们自己占用的 GPU
- 🔴 **红色**：我们的实验出问题（失败·异常中断·报错条）/ 红色急定 / 磁盘红警 / 逾期·重要待办
- 🟡 **黄色**：他人占用的 GPU
- ⚪ **灰色 / 静默**：空闲可用 GPU / 平时无异常静默项目
