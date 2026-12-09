# Research Board 外挂引用片段（按需贴入 Claude Code / Cursor / Codex / Antigravity）

```markdown
## Research Board 看板协作
- 本地看板根目录：`<看板根目录>/`；需要读写看板时先看目录下的 `AGENT_GUIDE.md`，统一走 `board.py` 写入并跑 `validate`。
- 只在有实质进展时更新看板（启停/收完实验、路线推进、需拍板分叉、阶段收尾），日常问答和小修不刷屏。
- 远端跑卡先看空卡与剩余磁盘（≤50G 先提醒），在 `tmux` 里用 `python3 <远端看板目录>/run_track.py -p <pid> --name <短名> -- <命令>` 启动；异常先汇报，不擅自改代码或重跑。
- 补录实验保持原 `run_id`、`tag` 留空；密码绝不写进受 Git 追踪的 `config/servers.json`（走 `board.py secret`）。
```
