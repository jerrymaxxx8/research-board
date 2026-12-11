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

[Screenshots](#screenshots) · [Features](#what-it-does) · [Try the demo](#try-the-demo) · [Install](#install) · [Servers](#add-gpu-servers) · [Agents](#connect-a-project-to-an-ai-agent) · [How it works](#how-it-works)

</div>

> [!NOTE]
> The interface, the agent guide and the changelog are in Chinese. Everything in the screenshots is sample data from [`demo/`](demo/): the projects, servers and people are made up.

## Screenshots

<p align="center"><img src="docs/assets/overview.png" alt="Global overview: focus projects with badges for running, failed, decision needed and records to add, and a to-do list grouped into today, upcoming and notes" width="100%"></p>

<p align="center"><img src="docs/assets/project.png" alt="Project page: remote runs on two GPU servers with one out-of-memory failure, three finished runs waiting to be recorded, decisions for you and the roadmap" width="100%"></p>

<p align="center"><img src="docs/assets/servers.png" alt="Server Resources page: two servers with four GPUs each, colored green for our runs, red for a failure, yellow for other people and grey for idle, with free disk space per path" width="100%"></p>

## What it does

- **Global overview.** Projects come into focus only while they have a run going, a failure, a decision waiting or finished runs to record. Next to them is a to-do list grouped into today, upcoming and notes.
- **Projects.** Each project has an overview (remote runs, decisions for you, roadmap), an experiment table and a timeline. The roadmap only plans the next one or two stages.
- **Experiment records.** Each run gets a time, a name, a tag and a note; metrics and parameters live in a drawer. Pin your baselines and compare up to five runs side by side.
- **GPU servers.** One SSH call per server shows every GPU, who is using it, how long it has run and how much disk is left. Runs that finished on a server but are not in the table yet appear as "to record".
- **One color language.** Green: our run is healthy. Red: our run failed, a disk is under 50 GB, or something is urgent. Yellow: someone else holds the GPU. Blue: finished and waiting to be recorded. Purple: server offline, showing the last cached snapshot. Grey: idle.
- **Made for working with agents.** Copy buttons turn the current state into a prompt: project context (brief or detailed), fill in finished runs, debug a failure, compare runs, reply to a decision. Agents write back through `board.py`, which locks files, writes atomically and validates.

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
