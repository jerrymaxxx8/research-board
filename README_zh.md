<div align="center">

<img src="assets/icon-192.png" alt="" width="72">

# Research Board

**一个本地科研看板，给你和 AI 编程助手一起推进的研究项目用。**

项目、路线、待你决定的事项、实验记录和 GPU 服务器，都在一个深色页面里。AI 通过一个小命令行工具更新看板，你负责查看、打勾和拍板。它运行在你自己的 Mac 上，只用 Python 标准库。

[![只用 Python 3.8+ 标准库](https://img.shields.io/badge/Python-3.8%2B%20stdlib%20only-3776AB)](#工作原理)
[![只在本机](https://img.shields.io/badge/listens%20on-127.0.0.1-2da44e)](#隐私与安全)
[![版本](https://img.shields.io/badge/version-0.7.14-8250df)](CHANGELOG.md)
[![许可证：MIT](https://img.shields.io/badge/license-MIT-2da44e)](LICENSE)

[English](README.md) · **简体中文**

[截图](#截图) · [功能](#功能) · [试用演示](#试用演示) · [安装](#安装) · [服务器](#添加-gpu-服务器) · [接入 AI](#把项目接入-ai) · [原理](#工作原理)

</div>

> [!NOTE]
> 截图里的内容全部来自 [`demo/`](demo/) 里的示例数据，项目、服务器和人名都是虚构的。

## 截图

<p align="center"><img src="docs/assets/overview.png" alt="全局总览：聚焦项目带有运行中、异常、待决定、待入表标签，待办清单按今天、未来计划、备忘分组" width="100%"></p>

<p align="center"><img src="docs/assets/project.png" alt="项目页：两台 GPU 服务器上的远端运行，其中一个显存溢出失败；3 个已跑完待入表的实验；待你决定和路线进度" width="100%"></p>

<p align="center"><img src="docs/assets/servers.png" alt="服务器资源页：两台各 4 张 GPU 的服务器，绿色是我们的实验、红色是失败、黄色是别人占用、灰色是空闲，并显示各路径剩余磁盘" width="100%"></p>

## 功能

- **全局总览**：只有正在跑实验、出了异常、有事等你决定或有实验待入表的项目才会出现在"聚焦项目"里。旁边是待办清单，按今天、未来计划、备忘分组。
- **项目页**：每个项目有总览（远端运行、待你决定、路线进度）、实验记录和时间线三个标签页。路线只规划眼前一到两个阶段。
- **实验记录**：每条记录有时间、名称、标签和备注，指标和参数放在侧边抽屉里。可以把基线置顶，最多 5 条并排对比。
- **GPU 服务器**：每台服务器一次 SSH，就能看到每张卡谁在用、跑了多久、磁盘还剩多少。服务器上已经跑完、但还没记进表的实验会显示为"待入表"。
- **统一的颜色含义**：绿色是我们的实验正常运行；红色是我们的实验失败、磁盘不足 50G 或紧急事项；黄色是别人占用的卡；蓝色是跑完待入表；紫色是服务器未连接、显示上次的缓存；灰色是空闲。
- **为和 AI 协作而设计**：各种"复制"按钮把当前状态变成给 AI 的提示词，包括项目上下文（精简或详细）、补录实验、排查失败、对比实验、回复决定。AI 通过 `board.py` 写回，带文件锁、原子写入和校验。

## 试用演示

```sh
git clone https://github.com/jerrymaxxx8/research-board.git
cd research-board
./demo.sh
```

它会用示例项目和两台模拟 GPU 服务器启动一个临时副本，地址是 http://127.0.0.1:9998。演示不需要 SSH，也不会碰你自己的 `config/` 和 `data/`。按 Ctrl-C 停止，临时副本随之删除。

## 安装

要求：macOS，有 3.8 或更高版本的 `python3`（Xcode 命令行工具自带的就可以）和 `ssh`。不需要安装其他东西。

```sh
git clone https://github.com/jerrymaxxx8/research-board.git ~/GitHub-Projects/research-board
cd ~/GitHub-Projects/research-board
./start.sh          # 后台启动，并打开 http://127.0.0.1:9999
./stop.sh           # 停止
```

装了 Microsoft Edge 时，`start.sh` 会用 Edge 打开页面。想要独立窗口和自己的 Dock 图标，可以用 Edge 的"将此站点作为应用安装"（Chrome 在"投放、保存和分享"→"将网页安装为应用"）。这个应用只记网址，`git pull` 更新后照样能用。

你自己的数据和代码放在一起，但不进 git：

| 路径 | 内容 |
| :-- | :-- |
| `config/servers.json` | 服务器：SSH 别名或地址、用户、密钥、监控的磁盘、远端看板目录 |
| `config/projects.json` | 项目顺序、归档状态和关联的服务器 |
| `config/.servers.secrets.json` | 只能密码登录的服务器的密码（权限 0600，可选） |
| `data/` | 每个项目一个文件夹（`project.json`、`timeline.jsonl`、`records.json`、`archive/`）以及 `todos.json` |
| `.cache/` | 服务进程号、日志和每台服务器的上次快照 |

格式可以参考 `config/servers.example.json` 和 `config/projects.example.json`。换电脑时，`config/` 和 `data/` 需要自己备份过去。

## 添加 GPU 服务器

在「服务器资源」页点 **+ 添加服务器**，或者用命令行：

```sh
python3 board.py server upsert -s gpu-a --name "RTX 3090" --ssh-host my-gpu-alias --disks "/data,/home"
python3 run_track.py --deploy-server gpu-a --remote-dir /data/me/research_board
```

- 最简单的是用 `~/.ssh/config` 里的别名；也可以用 `--host/--port/--user/--key-path/--proxy-jump`。
- 实时看卡需要免密公钥登录：看板用 `BatchMode=yes` 调用 `ssh`，从不输入密码。只能密码登录的服务器也可以保存密码（`python3 board.py secret -s gpu-a --password ...`），这样复制按钮和接入提示词里会带上它；但在配好公钥之前，GPU 卡片会一直显示未连接。
- `--deploy-server` 会把 `run_track.py` 传到服务器上，并把目录写回 `config/servers.json`。

之后在服务器的 tmux 里通过记账脚本启动实验：

```sh
python3 /data/me/research_board/run_track.py -p my-project --name kl02_full -- bash run.sh --kl 0.2
```

它只在实验开始和结束时各往服务器上的 `runs.jsonl` 写一行。看板就是靠它知道哪些卡是我们的、哪些实验失败了、哪些跑完的实验还没入表。没有通过记账脚本启动的进程，会按项目的远端目录来匹配，只在全局总览里标绿。

## 把项目接入 AI

1. 点项目列表旁的 **+ 接入**，勾选项目要用的服务器，然后在项目目录里把复制的提示词发给 Claude Code、Codex 或 Antigravity。
2. AI 会先问清它不知道的信息，再用 `board.py init` 登记项目，需要时部署记账脚本，并在项目的 `AGENTS.md` 里加一小段"Research Board"说明（再加一个首行是 `@AGENTS.md` 的 `CLAUDE.md`）。这段说明就是 [`AI_SNIPPET.md`](AI_SNIPPET.md)，其中的项目 ID 和看板路径会被填好。
3. 之后这个项目里的 AI 平时回答问题时不碰看板，只在主线节点更新：实验启动或结束、阶段完成、需要你拍板。它们按 [`AGENT_GUIDE.md`](AGENT_GUIDE.md) 操作，每次都以 `python3 board.py validate` 收尾。

其余的事在页面里做：给路线小步打勾、拍板决定、给实验打标签和置顶、加待办。快捷键：`Tab` 在全局总览和服务器资源之间切换，或在项目的标签页之间切换；`Shift+Tab` 直达服务器资源。

## 工作原理

<p align="center"><img src="docs/assets/how-it-works_zh.svg" alt="示意图：浏览器通过 HTTP 访问 127.0.0.1:9999 上的 server.py，它读写 config 和 data 里的 JSON 文件，并按需对每台 GPU 服务器发起一次 SSH（30 秒冷却）；AI 会话通过 board.py 写同样的文件，并在 GPU 服务器的 tmux 里通过 run_track.py 启动实验，run_track.py 写入 runs.jsonl" width="100%"></p>

| 文件 | 作用 |
| :-- | :-- |
| `server.py` | 监听 127.0.0.1 的 `ThreadingHTTPServer`。提供页面，数据没变时返回 ETag/304，在文件锁下原子写入 JSON |
| `index.html` | 整个前端就这一个文件。没有定时器，也不做后台轮询；只在你点击、按 Cmd+R 或切回窗口时刷新 |
| `remote_probe.py` | 每台服务器一条组合 SSH 命令（`nvidia-smi`、`ps`、`df`、`tmux`、`runs.jsonl` 末尾），最多 30 秒一次，结果缓存在 `.cache/` |
| `board.py` | 给 AI 用的命令行：`init`、`stage`、`roadmap`、`decision`、`record`、`timeline`、`archive`、`server`、`secret`、`validate` |
| `run_track.py` | GPU 服务器上的零依赖记账脚本，记录实验的开始和结束 |

[`ARCHITECTURE.md`](ARCHITECTURE.md) 列出了全部 HTTP 接口和数据结构。

## 隐私与安全

- 无论设置里怎么写，服务都只绑定 127.0.0.1，并拒绝来自其他来源的写请求。
- 密码从不写进 `config/servers.json`；`board.py validate` 会拦下其中的明文密码和私钥。
- 日志查看只读取项目记录或服务器上已记账实验里列出的日志文件，并且只在对应的服务器上读。
- 没有统计上报，也不访问外部网络：唯一的网络流量是你自己到服务器的 SSH。

## 版本历史

从 v0.1（2026-12-06）到 v0.7.13（2026-12-10），这个工具分七个阶段完成，每个阶段在本仓库里是一个提交；[`CHANGELOG.md`](CHANGELOG.md) 里有每个版本的详细说明。

## 许可证

[MIT](LICENSE)
