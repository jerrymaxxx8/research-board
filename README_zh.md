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

[功能导览](#功能导览) · [试用演示](#试用演示) · [安装](#安装) · [服务器](#添加-gpu-服务器) · [接入 AI](#把项目接入-ai) · [原理](#工作原理)

</div>

> [!NOTE]
> 截图里的内容全部来自 [`demo/`](demo/) 里的示例数据，项目、服务器和人名都是虚构的。

## 一眼看懂

<p align="center"><img src="docs/assets/overview.png" alt="全局总览：聚焦项目带有运行中、异常、待决定、待入表标签，待办清单按今天、未来计划、备忘分组" width="100%"></p>

看板只有三类页面：全局总览、服务器资源，以及每个项目自己的一页。左侧边栏在三者之间切换，每页顶部都有搜索、复制给 AI 和刷新。

<p align="center"><img src="docs/assets/page-map_zh.svg" alt="页面地图：全局总览包含聚焦项目和待办清单；服务器资源包含 GPU 卡片、磁盘余量和添加编辑服务器；项目页分总览、实验记录、时间线三个标签页，总览里有远端运行、待入表、待你决定、路线进度" width="100%"></p>

## 功能导览

### 全局总览

打开看板先看到这一页（见上方截图），回答"现在有什么要我管"。

- **聚焦项目**：只有正在跑实验、出了异常、有事等你决定或有实验待入表的项目才会出现，右侧标签写明各有几项。一切正常、没有动静的项目不占位置。点项目名进入项目页。
- **待办清单**：分成今天、未来计划、备忘三组，已完成的收在最下面。新增时可以选日期、标记重要；过期的显示红色"逾期"。每条待办可以展开写备注。

### 项目页

每个项目一页，分**总览**、**实验记录**、**时间线**三个标签页。总览由下面四块组成。

<p align="center"><img src="docs/assets/project.png" alt="项目页总览：远端运行、待入表、待你决定和路线进度" width="100%"></p>

#### 远端运行

<p align="center"><img src="docs/assets/remote.png" alt="远端运行：Lab-A 的 GPU 0 上一个实验显存溢出失败，显示报错；GPU 1 和 Lab-B 的 GPU 1 上各有一个实验在跑，显示显存、利用率、时长和启动命令" width="100%"></p>

这个项目关联的服务器上，哪些卡在跑我们的实验：显存、利用率、跑了多久、启动命令和 tmux 会话名都在卡片上。服务器标题旁是各路径的剩余磁盘，不足 50G 时变红。

实验失败时，那张卡变红并显示报错的最后一行。旁边的「复制排错」把失败信息整理好交给 AI；看过之后点「清除」让它消失。

#### 待入表

<p align="center"><img src="docs/assets/unrecorded.png" alt="待入表：三个在服务器上已经跑完、还没写进实验记录的实验，按服务器分组，每个都有复制补录和忽略按钮" width="100%"></p>

在服务器上已经跑完、但还没写进实验记录的实验会出现在这里，用蓝色标出。可以逐条「复制补录」交给 AI，也可以一次复制全部；不值得记录的点「忽略」。

#### 待你决定与路线进度

<p align="center"><img src="docs/assets/decisions.png" alt="左侧待你决定：两个问题，每个有两个选项、推荐标记和代价说明，第一个标为紧急；右侧路线进度：四个阶段，当前阶段展开成三个小步" width="100%"></p>

- **待你决定**：AI 遇到需要你拍板的问题，会写成一张卡片：背景、几个选项、推荐哪个、各自的代价。紧急的带红色标记。你点选一个选项，可以补一句备注，再点「已决定」；处理过的进入"已决定历史"。「复制全部已选」把你的选择一次交回给 AI。
- **路线进度**：只规划眼前一到两个阶段。当前阶段展开成小步，点方框打勾；已完成的阶段折叠成一行。

### 实验记录

<p align="center"><img src="docs/assets/records.png" alt="实验记录表：时间、实验名、彩色标签和备注，两条基线置顶，三条被勾选，右上角是清除勾选和并排对比按钮" width="100%"></p>

- 每条实验一行：时间、名称、标签和一句话备注。标签和备注可以直接点击修改，标签有五种颜色可选。
- 重要的结果（比如基线和主表实验）可以**置顶**，始终排在最前面。
- 默认只显示最近一部分，标签页上的 `17/20` 表示显示了 17 条、共 20 条；表格底部可以展开更多。
- **勾选**最多 5 条后点「并排对比」。

点任意一行，右侧滑出**详情抽屉**：指标、关键参数、复现命令，以及按需从服务器拉取的最后 100 行日志。

<p align="center"><img src="docs/assets/drawer.png" alt="实验详情抽屉：实验指标、关键参数、复现命令和查看最后 100 行日志按钮" width="62%"></p>

**并排对比**把勾选的实验排成几列，逐项对照指标和参数。打开"仅显示不同项"后，相同的行会被隐藏，只留下真正有差别的地方。

<p align="center"><img src="docs/assets/compare.png" alt="并排对比三条实验：实验指标和关键参数逐行对照，已勾选仅显示不同项" width="100%"></p>

### 时间线

<p align="center"><img src="docs/assets/timeline.png" alt="时间线：按时间倒序的进展日志，每条一句话，每行有勾选框和复制日志按钮" width="100%"></p>

项目的进展日志，按时间倒序，每条一句话：启动了什么、跑出了什么结果、做了什么决定。日志由 AI 写入，你也可以置顶某条。勾选几条可以一起复制。较早的条目会归档，需要时在底部加载。

### 服务器资源

<p align="center"><img src="docs/assets/servers.png" alt="服务器资源页：两台各 4 张 GPU 的服务器，绿色是我们的实验、红色是失败、黄色是别人占用、灰色是空闲，并显示各路径剩余磁盘" width="100%"></p>

所有服务器的所有卡在一页上：每张卡被谁占用、显存和利用率、跑了多久。我们的实验卡片可以点击，直接跳到对应项目。每台服务器可以编辑、调整顺序或折叠。

服务器连不上时，看板不会清空，而是用紫色显示上次的缓存和缓存时间，并提供「重试」。

<p align="center"><img src="docs/assets/offline.png" alt="Lab-B 未连接：它的四张卡用紫色显示上次的缓存，标题旁有缓存时间和重试按钮" width="100%"></p>

添加服务器在页面里填表即可：SSH 别名或地址、用户名、认证方式、要监控的磁盘、远端看板目录和跳板机。

<p align="center"><img src="docs/assets/add-server.png" alt="添加服务器表单：显示名、IP 或 Host、端口、用户名、密钥或密码认证、私钥路径、监控磁盘路径、远端看板目录、跳板机和 SSH 别名" width="55%"></p>

### 搜索

<p align="center"><img src="docs/assets/search.png" alt="搜索 KL 消融：结果来自实验记录，显示所属项目、标签、时间，匹配的词高亮" width="70%"></p>

顶部的「搜索」可以在所有项目的实验记录和时间线里查找，包括已经归档的旧日志。可以限定某个项目或只搜某一类，多个词之间是"同时包含"，匹配处高亮。在项目页里打开时，默认只搜当前项目。

### 和 AI 一起用

看板本身不运行 AI。分工是：AI 在你的编程会话里用 `board.py` 往看板写东西；你在页面上看、打勾、拍板，需要 AI 接手时点一下「复制」按钮，把整理好的提示词贴回会话。下图是一个实验从启动到入表的完整过程：

<p align="center"><img src="docs/assets/run-lifecycle_zh.svg" alt="实验流程：AI 经 run_track.py 启动实验，运行中显示绿色；正常结束后变成蓝色待入表，你复制补录交给 AI，AI 用 board.py 写入实验记录和时间线；报错退出后变成红色异常，你复制排错交给 AI，AI 修复后重新启动" width="100%"></p>

页面上的复制按钮有这几类：项目上下文（精简版用于日常续聊，详细版用于隔天或换模型）、补录实验、排查失败、单条实验、实验对比、选中的日志，以及你做出的决定。

新项目从侧边栏的「+ 接入」开始：勾选要用的服务器，复制接入提示词发给 AI，剩下的由 AI 完成（见[把项目接入 AI](#把项目接入-ai)）。不用服务器的纯写作项目也可以接入；没有实验记录时，项目页只显示总览和时间线两个标签页。

<p align="center"><img src="docs/assets/onboard.png" alt="接入新项目对话框：勾选要关联的服务器，然后复制接入指令" width="55%"></p>

### 颜色含义

<p align="center"><img src="docs/assets/colors_zh.svg" alt="颜色含义：绿色是我们的实验在跑；红色是需要你处理，包括实验失败、磁盘不足 50G、紧急决定和逾期待办；黄色是别人占用；蓝色是跑完待入表；紫色是服务器未连接、显示缓存；灰色是空闲" width="100%"></p>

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
