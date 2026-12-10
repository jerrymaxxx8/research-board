# Research Board 项目级外挂引用片段（贴入 `<项目根目录>/AGENTS.md`，`CLAUDE.md` 首行写 `@AGENTS.md` 即可通吃 Claude Code / Codex / Codex CLI / Antigravity）

```markdown
## Research Board 看板（按需状态同步）
- **定位**：本项目接入了本地 Research Board（ID：`<pid>`，本地看板目录：`<看板根目录>/`）。看板只是外部总览面板，服从本项目既有分工与当前对话节奏，不干扰正常思考。
- **默认静默**：论文讲解、细节答疑、概念推导、日常问答、零碎小修等局部任务，**无需读写看板**，专注当前对话即可。
- **仅在主线节点同步**：只有当会话真正推动项目主线（起停/收完远端实验、阶段推进或方向调整、产出影响主线的关键结论/里程碑、需拍板的重大分叉，或我主动说「同步下看板」）时，才按需速览 `data/<pid>/project.json`、`timeline.jsonl` 并顺手同步；若本项目已关联 GPU 服务器，跑远端实验时按看板最新配置（`config/projects.json` 与 `config/servers.json`）在 `tmux` 里套 `python3 <该机 remote_board_dir>/run_track.py -p <pid> --name <短名> -- <命令>`。
- **写入方式**：需要更新看板时再查阅看板根目录的 `AGENT_GUIDE.md`，统一走 `board.py` 写盘并跑 `validate`；同步后在回复末尾简短提一句即可。
```
