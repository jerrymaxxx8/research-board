# Changelog

记录 `research-board` 看板工具本身的版本演进（各科研项目的实验进展记录在各自 `data/<project_id>/` 内，不写在此处）。

## [v0.1.1] - 2026-12-06
- 滚动渲染减负：移除 `.topbar` 的 `backdrop-filter: blur(8px)` 与全页 `position: sticky`，改为纯不透明顶栏 + 单一独立滚动区 `.content-scroll`，大幅降低 Edge 滚动重绘 CPU。
- 缓存绝对零写盘：优化 `remote_probe.py` 缓存签名比对，当远端实质状态未变且 `.cache/` 文件已存在时永久跳过落盘（即使跨重启或超过 60 秒）。

## [v0.1.0] - 2026-12-06
- 落地 Step 1 完整本地 V1（100% Python 3.8+ 标准库 + 单文件纯静态 HTML，仅绑定 `127.0.0.1:9999`）。
- 完成 Linear/Raycast 精致深色主题（`Times New Roman + 宋体` 舒展排版 + 等宽对齐数字 + 严格六色微色）。
- 实现左侧可折叠多项目栏、全局总览、单项目 4 Tab（总览 / 实验与运行 / 时间线 / 参数对比 Diff）、右侧 60% 全量档案抽屉、三级规范化参数偏离与缺失审计、科研指标方向感知 Diff、单/批量复制回复与双档交接上下文。
- 内置 6 项底层减负优化（`ETag 304`、单次复合 SSH、日志按需白名单现拉、缓存节流落盘、原子写盘、前端零 `setInterval`）及 8 项防坑加固（`ThreadingHTTPServer`、`BatchMode=yes`、`\r` 进度条清洗等）。
- 配套交付 `board.py` 填表器、`run_track.py` 远端零依赖记账壳、`start.sh`/`stop.sh`、`AGENT_GUIDE.md`、`ARCHITECTURE.md` 及 3 个仿真示例项目。
