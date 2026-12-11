<div align="center">

<img src="assets/icon-192.png" alt="" width="72">

# Research Board

**A local dashboard for research projects you run together with AI coding agents.**

Projects, roadmaps, decisions, experiment records and GPU servers on one dark page. Agents keep it up to date through a small CLI; you read it, tick it off and decide. It runs on your Mac, with nothing but the Python standard library.

[![Python 3.8+ stdlib](https://img.shields.io/badge/Python-3.8%2B%20stdlib%20only-3776AB)](#how-it-works)
[![Local only](https://img.shields.io/badge/listens%20on-127.0.0.1-2da44e)](#privacy-and-security)
[![Version](https://img.shields.io/badge/version-0.7.14-8250df)](CHANGELOG.md)
[![License: MIT](https://img.shields.io/badge/license-MIT-2da44e)](LICENSE)

**English** · [简体中文](README_zh.md)

[Tour](#feature-tour) · [Try the demo](#try-the-demo) · [Install](#install) · [Servers](#add-gpu-servers) · [Agents](#connect-a-project-to-an-ai-agent) · [How it works](#how-it-works)

</div>

> [!NOTE]
> The interface, the agent guide and the changelog are in Chinese. Everything in the screenshots is sample data from [`demo/`](demo/): the projects, servers and people are made up.

## At a glance

<p align="center"><img src="docs/assets/overview.png" alt="Home: focused projects with running, error, decision and to-record badges, and a to-do list grouped into today, upcoming and notes" width="100%"></p>

The board has three kinds of page: Home, Servers, and one page per project. The left sidebar switches between them. Every page has search, copy-for-AI and refresh at the top.

<p align="center"><img src="docs/assets/page-map.svg" alt="Page map: Home holds focused projects and the to-do list; Servers holds GPU cards, free disk and the add or edit server form; a project page has Overview, Records and Timeline tabs, and Overview holds remote runs, runs to record, decisions and the roadmap" width="100%"></p>

## Feature tour

Button names below are given in English, with the Chinese label you see on screen in brackets.

### Home

The first page answers one question: what needs me right now? (See the screenshot above.)

- **Focused projects** lists only projects with a run going, an error, a decision waiting or a finished run to record. Badges say how many of each. Quiet projects take no space. Click a name to open the project.
- **To-do list**, grouped into today, upcoming and notes, with finished items folded at the bottom. When you add one you can set a date and mark it important; overdue items turn red. Each item can hold a note.

### Project page

Each project has an **Overview**, **Records** and **Timeline** tab. The overview is made of the four panels below.

<p align="center"><img src="docs/assets/project.png" alt="Project overview: remote runs, runs to record, decisions and roadmap" width="100%"></p>

#### Remote runs

<p align="center"><img src="docs/assets/remote.png" alt="Remote runs: on Lab-A GPU 0 a run failed with an out-of-memory error; on Lab-A GPU 1 and Lab-B GPU 1 runs are going, with memory, utilization, duration and launch command" width="100%"></p>

Which GPUs on this project's servers are running our experiments: memory, utilization, run time, launch command and tmux session are on each card. Free disk per path sits beside the server name and turns red under 50G.

When a run fails, its card turns red and shows the last error line. **Copy debug** (复制排错) packs up the failure for the AI; **Clear** (清除) dismisses it once you have seen it.

#### To record

<p align="center"><img src="docs/assets/unrecorded.png" alt="To record: three runs that finished on the servers but are not in the records yet, grouped by server, each with copy backfill and ignore buttons" width="100%"></p>

Runs that finished on a server but are not in the records yet show up here in blue. Copy them for the AI one at a time (**复制补录**) or all at once (**复制全部**); runs not worth keeping can be ignored (**忽略**).

#### Decisions and roadmap

<p align="center"><img src="docs/assets/decisions.png" alt="Left, decisions: two questions, each with two options, a recommended mark and a cost note, the first marked urgent. Right, roadmap: four stages, the current one expanded into three steps" width="100%"></p>

- **Decisions**: when the AI needs you to choose, it writes a card with the context, the options, its recommendation and what each option costs. Urgent ones carry a red mark. Pick an option, add a note if you like, and press **Decided** (已决定); it moves to the decision history. **Copy all selected** (复制全部已选) hands your choices back to the AI in one go.
- **Roadmap** plans only the next one or two stages. The current stage opens into small steps you tick off; finished stages fold into one line.

### Records

<p align="center"><img src="docs/assets/records.png" alt="Records table: time, experiment name, colored tag and note; two baselines pinned at the top, three rows selected, with clear selection and side-by-side buttons" width="100%"></p>

- One row per experiment: time, name, tag and a one-line note. Click a tag or note to edit it in place; tags come in five colors.
- **Pin** key results, such as the baseline and the main-table run, so they always stay on top.
- Only the most recent rows show at first. `17/20` on the tab means 17 of 20 are shown; load more at the bottom of the table.
- **Select** up to five rows and press **Side by side** (并排对比).

Click any row to slide out the **detail drawer**: metrics, key parameters, the command to reproduce it, and the last 100 log lines, fetched from the server when you ask.

<p align="center"><img src="docs/assets/drawer.png" alt="Detail drawer: metrics, key parameters, reproduce command and a button to show the last 100 log lines" width="62%"></p>

**Side by side** lines up the selected runs as columns, metric by metric and parameter by parameter. Turn on **only differences** (仅显示不同项) to hide the rows that are the same.

<p align="center"><img src="docs/assets/compare.png" alt="Three runs side by side: metrics and parameters row by row, with only differences turned on" width="100%"></p>

### Timeline

<p align="center"><img src="docs/assets/timeline.png" alt="Timeline: a newest-first progress log with one sentence per entry, a checkbox and a copy button on each row" width="100%"></p>

The project's progress log, newest first, one sentence per entry: what was started, what came out, what was decided. The AI writes it; you can pin an entry, or select several and copy them together. Older entries are archived and load at the bottom when you need them.

### Servers

<p align="center"><img src="docs/assets/servers.png" alt="Servers page: two servers with four GPUs each; green is our run, red a failure, yellow someone else, gray idle, with free disk per path" width="100%"></p>

Every GPU on every server on one page: who is on it, memory and utilization, and for how long. Cards running our experiments are clickable and jump to their project. Servers can be edited, reordered or folded.

When a server cannot be reached the board does not go blank: its cards turn purple and show the last snapshot and its time, with a **Retry** (重试) button.

<p align="center"><img src="docs/assets/offline.png" alt="Lab-B offline: its four GPUs shown in purple from the last snapshot, with the snapshot time and a retry button beside the name" width="100%"></p>

Adding a server is a form on the page: SSH alias or address, user, key or password, disks to watch, the remote board folder and a jump host.

<p align="center"><img src="docs/assets/add-server.png" alt="Add server form: display name, IP or host, port, user, key or password, key path, disks to watch, remote board folder, jump host and SSH alias" width="55%"></p>

### Search

<p align="center"><img src="docs/assets/search.png" alt="Searching for KL 消融: results from the records, each with its project, tag and time, matches highlighted" width="70%"></p>

Search looks through the records and timelines of every project, archived timeline entries included. Narrow it to one project or one kind; several words must all match, and matches are highlighted. Opened from a project page, it searches that project by default.

### Working with an AI agent

The board runs no AI itself. The AI writes to the board with `board.py` from your coding session; you read, tick and decide on the page, and when the AI should take over you press a copy button and paste the prepared prompt back into the session. Here is one experiment from start to record:

<p align="center"><img src="docs/assets/run-lifecycle.svg" alt="Run lifecycle: the AI starts a run through run_track.py and it shows green while running; when it finishes it turns blue in To record, you copy the backfill prompt to the AI and it writes the record and timeline with board.py; when it errors it turns red, you copy the debug prompt to the AI and it fixes and restarts the run" width="100%"></p>

The copy buttons cover project context (short for everyday follow-ups, detailed for the next day or a different model), backfilling runs, debugging failures, a single run, a comparison, selected log entries, and your decisions.

A new project starts from **+ 接入** (onboard) in the sidebar: pick its servers, copy the onboarding prompt to the AI, and it does the rest (see [Connect a project](#connect-a-project-to-an-ai-agent)). Writing-only projects without servers work too; with no records, a project page shows only the Overview and Timeline tabs.

<p align="center"><img src="docs/assets/onboard.png" alt="Onboard dialog: tick the servers the project uses, then copy the onboarding prompt" width="55%"></p>

### Colors

<p align="center"><img src="docs/assets/colors.svg" alt="Colors: green is our run going; red needs you, for a failed run, under 50G free disk, an urgent decision or an overdue to-do; yellow is someone else's; blue is finished and waiting to be recorded; purple is an offline server showing its cached snapshot; gray is idle" width="100%"></p>

## Try the demo

```sh
git clone https://github.com/jerrymaxxx8/research-board.git
cd research-board
./demo.sh
```

This runs a throwaway copy with the sample projects and two simulated GPU servers at http://127.0.0.1:9998, without SSH and without touching your own `config/` or `data/`. Press Ctrl-C to stop; the copy is deleted.

## Install

Requirements: macOS with `python3` 3.8 or later (the one from the Xcode command-line tools is fine) and `ssh`. Nothing else to install.

```sh
git clone https://github.com/jerrymaxxx8/research-board.git ~/GitHub-Projects/research-board
cd ~/GitHub-Projects/research-board
./start.sh          # starts the server in the background and opens http://127.0.0.1:9999
./stop.sh           # stops it
```

`start.sh` opens the page in Microsoft Edge when it is installed. To get a separate window with its own Dock icon, use Edge's "Install this site as an app" (in Chrome: "Cast, save, and share" → "Install page as app"). The app only stores the address, so it keeps working after `git pull`.

Your own data lives next to the code but is ignored by git:

| Path | Contents |
| :-- | :-- |
| `config/servers.json` | Servers: SSH alias or host, user, key, disks to watch, remote board directory |
| `config/projects.json` | Project order, archive state and linked servers |
| `config/.servers.secrets.json` | Passwords for password-only servers (mode 0600, optional) |
| `data/` | One folder per project (`project.json`, `timeline.jsonl`, `records.json`, `archive/`) and `todos.json` |
| `.cache/` | Server process id, log and the last snapshot of each server |

`config/servers.example.json` and `config/projects.example.json` show the format. Back up `config/` and `data/` yourself if you move to another Mac.

## Add GPU servers

Add a server with **+ 添加服务器** on the Server Resources page, or from the command line:

```sh
python3 board.py server upsert -s gpu-a --name "RTX 3090" --ssh-host my-gpu-alias --disks "/data,/home"
python3 run_track.py --deploy-server gpu-a --remote-dir /data/me/research_board
```

- An alias from `~/.ssh/config` is simplest; `--host/--port/--user/--key-path/--proxy-jump` work too.
- The live GPU view needs key-based SSH: the board runs `ssh` with `BatchMode=yes` and never types a password. For a password-only server you can still store the password (`python3 board.py secret -s gpu-a --password ...`) so the copy buttons and agent onboarding include it, but the GPU cards stay offline until a key is set up.
- `--deploy-server` copies `run_track.py` to the server and records the directory in `config/servers.json`.

Then start experiments on the server through the tracker, inside tmux:

```sh
python3 /data/me/research_board/run_track.py -p my-project --name kl02_full -- bash run.sh --kl 0.2
```

It writes one line when the run starts and one when it ends to `runs.jsonl` on the server. That is how the board knows which GPUs are ours, which runs failed and which finished runs still need a record. Processes started without the tracker are matched by the project's remote folder and shown in green on the overview only.

## Connect a project to an AI agent

1. Click **+ 接入** next to the project list, pick the servers the project uses and paste the copied prompt into Claude Code, Codex or Antigravity, in the project's folder.
2. The agent asks for anything it does not know, registers the project with `board.py init`, deploys the tracker if needed and adds a short "Research Board" section to the project's `AGENTS.md` (plus a `CLAUDE.md` that starts with `@AGENTS.md`). The section is [`AI_SNIPPET.md`](AI_SNIPPET.md) with the project id and board path filled in.
3. From then on, agents in that project stay quiet during ordinary questions and update the board only at milestones: a run started or finished, a stage done, a decision needed. They follow [`AGENT_GUIDE.md`](AGENT_GUIDE.md) and always end with `python3 board.py validate`.

You do the rest in the page: tick roadmap steps, resolve decisions, tag and pin runs, add to-dos. Shortcuts: `Tab` switches between the overview and Server Resources, or between a project's tabs; `Shift+Tab` jumps to Server Resources.

## How it works

<p align="center"><img src="docs/assets/how-it-works.svg" alt="Diagram: the browser talks HTTP to server.py on 127.0.0.1:9999, which reads and writes config and data JSON files and makes one SSH call per GPU server on demand with a 30 second cooldown; AI agent sessions write the same files through board.py and start runs on the GPU server in tmux through run_track.py, which writes runs.jsonl" width="100%"></p>

| File | Role |
| :-- | :-- |
| `server.py` | `ThreadingHTTPServer` on 127.0.0.1. Serves the page, answers with ETag/304 when nothing changed, writes JSON atomically under a file lock |
| `index.html` | The whole front end in one file. No timers and no background polling; it refreshes when you click, press Cmd+R or come back to the window |
| `remote_probe.py` | One compound SSH command per server (`nvidia-smi`, `ps`, `df`, `tmux`, the tail of `runs.jsonl`), at most once every 30 seconds, cached in `.cache/` |
| `board.py` | CLI for agents: `init`, `stage`, `roadmap`, `decision`, `record`, `timeline`, `archive`, `server`, `secret`, `validate` |
| `run_track.py` | Zero-dependency wrapper on the GPU server that records the start and end of a run |

[`ARCHITECTURE.md`](ARCHITECTURE.md) lists every HTTP endpoint and the data layout.

## Privacy and security

- The server always binds to 127.0.0.1, even if the settings say otherwise, and refuses write requests from other origins.
- Passwords never go into `config/servers.json`; `board.py validate` rejects plaintext passwords and private keys there.
- The log viewer only reads log files listed in the project's records or in the server's tracked runs, on the server they belong to.
- No telemetry, no external requests: the only network traffic is your own SSH to your servers.

## Version history

The tool was built in seven stages from v0.1 (2026-12-06) to v0.7.13 (2026-12-10); each stage is one commit in this repository, and [`CHANGELOG.md`](CHANGELOG.md) has every release in detail.

## License

[MIT](LICENSE)
