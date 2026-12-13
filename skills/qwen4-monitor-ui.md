---
name: qwen4-monitor-ui
description: MSI 悬浮窗 v4/v5（简洁版/全面版）设计与本地 Qwen4 摘要/token 成本统计：v5 增加双车道、30s/10m/5h 性能、DeepSeek-Flash 精确明细、任务卡抽屉、字体与渐入；v4 保留 fallback。适用于监控器/Agent 输出界面/未来 API 输出人话层。
---

# Qwen4 悬浮窗 v4：简洁版 + 全面版 + 本地摘要成本统计

## 何时用
- 修改 MSI 桌面悬浮窗/监控器（`I:\AI\tools\monitor\`）。
- 需要给普通用户看的“简洁版”Agent 输出：隐藏工具调用/思考/JSON/完整路径，只保留人话摘要、步骤、进展、产物。
- 要用本地 Qwen4（Strata :8085）做内容压缩，并统计 token/成本节省。
- 为未来云端 API 输出做“人话层”技术积累。

## 架构与文件
| 文件 | 职责 |
|---|---|
| `I:\AI\tools\monitor\msi_monitor_v4.py` | Tk 悬浮窗：简洁/全面、右上角简/全、几何记忆、Qwen4 摘要、footer 统计 |
| `I:\AI\tools\monitor\mon_ai.py` | `Summarizer`：Qwen4 OpenAI 兼容调用、digest、JSON 解析、防抖/节流/超时/退避/缓存、`ai_stats.json`/`ai_calls.jsonl` |
| `I:\AI\tools\monitor\mon_settings.py` | schema v4：`mode`、`geometry_simple`/`geometry_full`、`ai`、`fold.tool_open` |
| `I:\AI\tools\monitor\mon_hidden_launch.py` | launcher：优先 v4、回退 v3；Popen 隐藏 + nvidia-smi→pynvml |
| 任务 `MSI_MonV3` | action=`pythonw mon_hidden_launch.py --source local`；Interactive 会话 |
| `capture_tk.ps1` | session 1 PrintWindow 抓 Tk 窗口；**必须 SetProcessDPIAware**，否则 591 物理宽被截成 473 |

## 简洁版 UI 规范（氢两轮评审落地）
- 591×540（简洁自动高度）/ 591×743（全面）；两套 geometry 分开记忆；切模式恢复各自尺寸。
- 外边距 16px；任务卡内边距 16/12；状态条 32px。
- 字号：主标题 `-15px` bold，正文 `-13px`，辅助 `-12px`，统计 `-11px`；辅色不低于 `#7D8590`。
- 结构：状态条（绿/琥珀 + 队列）→ 任务卡（任务名/一句人话/第X/Y步+ETA/进度条/说明）→ 3 条动作型进展 → 产物（仅文件名）→ 分隔线 + footer（Qwen4 次数/省 token/¥/V3参考）。
- 简/全开关：右上角，选中深灰底 `#2D333B` + 1px 蓝边 `#4493F8`，不要亮蓝大按钮。
- 失败/重试：状态点转琥珀 `ST_WARN`，文案“运行中（有重试）”；状态条不再重复 ETA。
- 兜底文案禁止出现路径/文件名：`当前任务` / `正在处理第N步` / `正在读取文件，等待新的进展` / `读取文件`。

## 全面版兼容
- 保留队列/解码/功率/ETA、当前任务、输出流、工具、产物、状态、设置、迷你。
- `out_text`/`tool_text` 均 `wrap="char"`，右侧 pad 12px；加竖向 Scrollbar；长 JSON/路径不再横向溢出。
- 工具组名用人话（`mon_ai.human_tool`）；展开态写 `settings.fold.tool_open` 持久化。
- 状态行追加 `Qwen4省¥x.xx`；折叠默认：output 开、tools 折、artifacts 开。

## 本地 Qwen4 摘要管线
- 端点 `http://127.0.0.1:8085/v1/chat/completions`；model `qwen4-35b-a3b-ud-iq4_xs`；Bearer key `<work-drive>:/AI/files/llm_bench_20261206/strata_api.key`。
- digest：任务 ID、步骤、队列/ETA、最近 8 个动作（工具人话名+basename+状态）、最近 900 字清洗文本（去 think/JSON/路径）、产物 basename；≤2200 字。
- Prompt 输出 JSON：`{"task":"≤10字","headline":"≤18字","detail":"≤50字","progress":["≤18字","最多3条"]}`；规则：禁工具名/路径/JSON/代码；progress 只写具体动作，不重复队列/ETA；detail 不重复 headline。
- 调度：`debounce_s=10`、同一步 20s 节流、同 digest 不重复、单飞行；`timeout_s=60`；失败 30s 退避 + 规则摘要兜底；缓存最近 30 个 digest。
- 线程：`threading.Thread(daemon)` + `poll()`；Tk 主线程每 tick 取结果；绝不在 UI 线程发 HTTP。
- Qwen4 是 reasoning 模型：`max_tokens=220`（否则 content 可能为空）；usage 含 `reasoning_tokens`。

## token/成本统计（真实可审计）
- `ai_stats.json` 字段：calls、prompt_tokens、completion_tokens、reasoning_tokens、raw_chars、raw_tokens_est、latency_s、cloud_in/out/total_yuan、local_electric_yuan、saved_tokens、net_saved_yuan、last。
- 公式：
  - `raw_tokens_est = raw_chars / 3.5`
  - `saved_tokens += max(0, raw_tokens_est - prompt_tokens)`（压缩后少传云端的上下文）
  - `cloud_in = raw_tokens_est/1e6 * in_price`（DeepSeek-V3 参考 ¥2/M）
  - `cloud_out = completion_tokens/1e6 * out_price`（¥8/M）
  - `local_electric = power_w * latency_s / 3600 / 1000 * 0.6`（0.6 元/kWh）
  - `net_saved = cloud_total - local_electric`
- 每次调用追加 `ai_calls.jsonl`（无内容/无密钥），footer 显示累计；settings 面板显示 `stats_text()` 明细。
- 云价是**参考价**、可配置；token 数是真实 usage/估算，不是云账单。

## 生产实测（2026-12-11，截至 13:21 共 24 次）
- 本地：prompt 13,038 / completion 4,518（reasoning 3,048）；原始上下文 490,482 chars≈140,126 tok；本地延迟合计 497s。
- 云端等价：¥0.316396；本地电费 ¥0.011209；净省 **¥0.305187**；少传云端 **127,088 tok**。
- 典型单次（13:21）：prompt 604 / completion 183（reasoning 127）/ raw 4,926 tok / 43.3s / 净省 ¥0.0103。

## 部署/重启/截图
```powershell
# 1) 备份 + 部署（从 WU）
scp msi_monitor_v4.py mon_ai.py mon_settings.py mon_hidden_launch.py desktop-direct:<monitor-dir>/
# 2) 停旧 launcher，改 settings（mode/geometry/ai），启动任务
Get-CimInstance Win32_Process | ? { $_.Name -eq 'pythonw.exe' -and $_.CommandLine -like '*mon_hidden_launch*' } | Stop-Process -Force
schtasks /end /tn MSI_MonV3; schtasks /run /tn MSI_MonV3
# 3) 验证：mon_boot.ok 出现 v4、无 mon_crash.log；session1 有 mon_hidden_launch
# 4) 截图：capture_tk.ps1（session1 计划任务，PrintWindow + SetProcessDPIAware）→ mon_window.png
```
- 切换：标题栏 `简/全`；`_set_mode` 保存当前模式 geometry、恢复目标模式；简洁 540、全面 743；`settings.json` 持久化。
- 截图坐标与按钮位置会随模式/标题宽度变化；坐标点击前先抓图确认，别硬编码旧坐标。

## 坑表（全部踩过）
1. **Qwen4 主任务占满时摘要会排队/超时**：20s 必超时；用 60s + 30s 退避 + 规则摘要；footer 不要暴露 `TimeoutError`。
2. **简洁 footer 被裁**：480 高不够（AI 两行说明+3 进展）；用 540；footer/sep 改为 top pack，别用 side=bottom 挤在底部。
3. **DPI 截图截右 118px**：session1 PowerShell 默认 DPI-unaware，`GetWindowRect` 473×594 而实际 591×743；`SetProcessDPIAware()` 后 PrintWindow 才完整。
4. **Tk pack 顺序**：footer/sep 用 `side=bottom` 后加 side=bottom 会颠倒；简洁直接用 top pack + 分隔线在上。
5. **模式 geometry 互相覆盖**：`geometry` 单键会让简洁高度污染全面；必须 `geometry_simple`/`geometry_full` 双键，`_save_geometry` 按当前模式写。
6. **工具 JSON/路径单行溢出**：`tool_text wrap="none"` 是根因；改 `wrap="char"` + 右 pad 12 + Scrollbar；omni 只给了这一条 WARN。
7. **Qwen4 content 为空**：`max_tokens` 太小会被 reasoning 吃光；用 220；解析前剥 code fence/取第一个 JSON。
8. **并发会话改文件**：`mon_data.py`/`msi_monitor_v3.py` 被其他会话反复重写；v4 独立、launcher 优先 v4/回退 v3；`mon_ai`/`mon_settings`/v4 为我们所有。
9. **工具展开态**：`fold.tool_open` 持久化，重启后保留；用户可点组头折叠。
10. **坐标点击**：简/全按钮在选中态加 border 后会右移 2px；用截图测坐标，别沿用旧 x。

## 未来 API 输出复用
- 把云端 Agent 的流式消息（role/tool/think）映射成 `mon_data` 同构 `d`：`current/steps/stream/tools/artifacts`。
- 直接复用 `mon_ai.Summarizer`：digest→Qwen4 JSON→`task/headline/detail/progress`；简单 UI 的三段式即可作为云端 Agent 的“人话层”。
- 统计同一套 `ai_stats`：本地压缩省下的上下文 token/云端等价成本可跨项目对比；云价按实际供应商配置。
- 原则：内部事件只进 digest，不进最终 UI；用户只看到结论/进展/产物/可解释状态。

## v5（2026-12-11 实机，v4 fallback）

### 文件与启动
| 文件 | 职责 |
|---|---|
| `msi_monitor_v5.py` | 继承 v4：标题车道带、性能卡、任务抽屉、统计/历史/新对话、字体、渐入 |
| `mon_data_v5.py` | 双车道数据：recent_sessions(2)、每会话 tools/artifacts/usage/tps/cache/running |
| `mon_stats.py` | perf1s 30s/10m/5h：尾部读、未来行防护、跨天、功率/峰值/Wh/电费、per-card |
| `mon_tokens.py` | DS-Flash 峰谷价、输入/命中/未命中/输出/合计、seed、报告 |
| `mon_tasks.py` | 任务卡扫描/顺序、MON 新建/插队、ledger 补账 reconcile、历史上下文 |
| `mon_ai_v5.py` | Qwen4 摘要 + cache_prompt + engine 缓存命中 + DS 明细 |
| `engine_usage.py` | 解析 `prompt N = reused + read` 并按 N 对齐 |
| `mon_settings_v5.py` | schema v5：566/860 几何、font_scale/ui_font/mono_font/perf_range/lane_id |
| `mon_hidden_launch.py` | v5→v4→v3，异常写 `mon_launch.err` 后回退 |

### 双车道
- `recent_sessions(2)`；每条车道从 trace 的 `c_tok/s` 算最近/均值 tps，从 session usage 算 p/c，从 engine log 按 `p_tok` 对齐 `reused` 得缓存命中。
- 近 180s 有 session 写入视为 running，旧 ledger 的失败不显示“!”。
- 标题带 L1/L2 同时显示 t/s，点选切换简洁/全面内容；3 条会挤爆，限 2 条。

### 性能三视图
- `perf1s_YYYYMMDD.csv`：`ts,power_w,temp_c,util,vram_mib,sm_mhz,fan_pct,tps,card`；从文件尾读，30s/10m/5h，跳过 `ts > now+5` 的未来行，5h 可读昨天。
- 功率是整卡；耗电 `Wh`（曾误标 kWh），电费 0.6 元/kWh；峰值/均值。
- **per-lane 实时 t/s 必须用 trace 的最近一步**；CSV `card` 是 `latest_session` 快照，只能做历史兜底，不能当精确车道归属。

### DeepSeek-Flash 明细
- 官方 USD/1M：峰 hit .006 / miss .30 / out 1.20；谷 .003/.15/.60；人民币 ¥.04/¥2/¥8 与 ¥.02/¥1/¥4；峰时 UTC 周一至五 01-04、06-10（北京 09-12、14-18），节假日未扣除。
- 首启 `seed_stats` 用 `ai_calls.jsonl` 回填历史（旧行无 cache_hit 的用 engine log 按 prompt 对齐；实机覆盖 1392/1411=98.7%），之后逐次写 `cache_hit/cache_miss/total/peak/ds_cost`。
- 实机 seed：1411 次，input 858,968 = hit 260,584 + miss 598,384，output 253,252，total 1,112,220，缓存 30.3%，DS ¥2.09151（峰 436 次/谷 975 次），不压缩云端等价 ¥10.826865，净省 ¥8.16339。
- 口径必须标注：本地 usage 同数量折算、非云端账单；缓存是本地 engine 前缀复用。

### 任务卡/对话框
- 顺序 `cards_b2/.monitor_order.json`；`b2_runner.py` 下次启动读取（`B2-{stem}` 索引），不改运行中的批次。
- 对话框创建 `MON-<ts>.md`：可只入待办，或立即 agent_loop2 插队（不固定 id_slot；双槽忙则等待）。B2 卡在 b2_runner 运行时禁止手动启动，防重复。
- `reconcile()` 每 10s 扫 trace report：report mtime 晚于 ledger 最后 ts 且 finished 的 B2/MON 补账（重启 monitor 后仍能收口）；完成后卡可点开历史 report/session。
- 任务抽屉底部有 设置/统计/新对话；标题栏 `⋯` 在 591 宽会被挤掉，设置入口放抽屉。

### 字体/渐入/布局
- `font_scale` 0.8–1.6、界面/等宽字体，改后立即 configure 所有 tkfont.Font；简单模式按 scale 自动加高。
- 全面版新文本用 tag 前景色 `BG_CARD→TX_PRI` 10 帧×30ms 渐入；`set_stream` 整段/`append_stream` 增量；9000 行保护不变。
- 简洁 566、全面 860；全面版性能卡 10 行区，2 车道 sparkline；输出默认展开，折叠会留空但属 v4 行为。

### v5 坑（全部踩过）
1. 耗电单位 Wh 被写成 kWh（10min 36.7W → 6.1Wh，不是 6.1kWh）。
2. perf CSV 的 card 是快照，per-lane 111/74 t/s 与 trace 11/6 不一致；以 trace 为准。
3. v4 状态行 `Qwen4省¥` 后再拼 DS 会裁切；先删旧后缀再拼。
4. 3 条车道标题带挤爆；限 2 条。
5. 运行中车道被旧 ledger 标记“!”；180s mtime 视为 running。
6. monitor 重启会杀死 launch 线程的 ledger watcher；用 reconcile 补账。
7. 标题栏 `⋯` 被挤掉；设置放任务抽屉底部。
8. MSI 夜间 23:53 离线（禁开机 23:00-06:40，不可 WOL）；用户指定 12-12 07:20 开机，Cron 07:20 后先 ping/等开机，仍不通才 WOL（不加 `--force`）。
9. 设置面板字体 Scale 初始化会触发 command；`hasattr(settings_saved)` 防御。
10. 覆盖 v4 设置时 `cloud_ref` 可能是 mojibake；v5 不用旧 V3 字段。

### 验收
- task `20261211-233812-msi-v5-ds-flash-token`，nonce `3c30f6f3d3f255a1`，criteria `evidence/v5_criteria.md`；截图 `monitor_src/mon_v5_window.png`（简洁+抽屉）、`mon_v5_full3.png`（全面+性能卡+双车道+DS 状态）。剩余设置/统计/新对话/历史/L2/30s/5h 点击验收因 MSI 夜间离线排 07:20 开机后；旧任务 07:38 过期则同判据新建。

## v6 第三轮（2026-12-12 实机，任务抽屉/图表/并发门）

### 已落地的修复
- **任务抽屉卡顿根因**：`_render_tasks` 在 Tk 主线程同步调 `mon_tasks.running_agents()`，后者 `psutil.process_iter` 全进程 cmdline 扫描，MSI 上可卡 10–30s，窗口久不映射（截图全黑、`hwnd=0`）。改为 **后台线程取数 + queue.Queue**，`_tick` 里 `_poll_tasks()` 回主线程更新 Treeview；`running_agents` 改为 **文件驱动**（`*.queue.json` 等待、`*.pid` 运行、近 180s `*.session.json` 兜底），不再全进程扫描；`agent_loop2` 拿到槽后写 `agent_traces/<run>.pid`，退出删除。
- **旧进程不持 lane 锁**：`agent_loop2.run` 在拿槽前用 `psutil` 数 `agent_loop2.py` 进程（排除自己 run-id），≥2 就每 5s 轮询直到 <2，兼容旧版未接入 lane 的进程；第 3 个任务稳定写 `queue.json waiting=true`，UI 显示“排队 · 等空闲槽”。
- **运行中 tab 可读性**：抽屉宽 220→300；ID 列显示 `B020` 短号；标题列显示 session `task` 第一行（如“蒸馏任务 B020 · bailian-harness”）；计数改为“运行 N / 2 · 排队 M”；已完成 session 用 `agent_traces/<run>.json` 的 `finished` 过滤，不再把刚结束的任务算 running。
- **性能图**：每次 `_render_perf` 主动 `query_range` 并赋值 `_v5_perf_q`（不再因启动空查询缓存“等待采样”）；画布 120px；y 轴 0/中/峰值 + 三条网格线；x 轴首末时间；总面积填充 + 总曲线 2px + 双车道同尺度 1px + 功率底部 28% 独立缩放；30s/10m/5h 正常切换。
- **顶部/状态行**：标题缩为 `QWEN4`（模式由简/全高亮表达），隐藏重复 `⋯`（齿轮仍在车道条），mode_frame 右 padding 8；状态行缩为 `serve UP · 267k tok · ¥2.09 · 缓存31%`，不再右裁。
- **设置/统计/新对话**：均已实机打开验证；新对话会先关闭统计/设置/历史，避免叠层；设置含字号 1.00x、界面/等宽字体、指标开关、刷新 600ms、DS 明细。

### 远程验收钩子（无鼠标）
- 在 `I:\AI\tools\monitor\` 放 `mon_cmd.txt`：`tab:pending|tab:running|tab:done`、`stats`、`settings`、`settings0`、`new`、`range:30|600|18000`、`history:<id>`、`close`；`_tick` 读取后删除并执行。
- 放 `mon_shot.flag`：monitor 在自己进程内 `PIL.ImageGrab.grab(bbox=窗口矩形)` 存 `mon_v6_window.png`（同桌面，避免跨虚拟桌面 `PrintWindow` 黑图/挂起）。
- **坑**：用 `schtasks /run` 反复启停同一任务会卡在 Running/IgnoreNew；每次重建一个新任务名最稳。Tk `overrideredirect` 顶层在别的虚拟桌面时 `EnumWindows`/`PrintWindow` 找不到或黑图，必须用进程内截图。
- **坑**：`mon_v6.pid` 旧 PID 被系统复用会让单实例判断误杀新进程；要 `psutil.Process(old).cmdline()` 含 `mon_hidden_launch` 才算活跃。

### 实机截图
`mon_v6_30s.png`（30秒/图例/轴/曲线）、`mon_v6_5h.png`（5时/采样16461/617Wh）、`v6_pending2.png`（待办197）、`v6_settings.png`、`v6_stats.png`、`v6_new2.png`、`mon_v6_wait.png`（第3任务排队，PID 21308 waiting=true）。

## 关联
[[strata-qwen4-msi-deployment]]、[[hardware-status]]、[[msi-monitor-v5-dual-lane-ds]]、skill `strata-local-llm`、`ui-ux-pro-max`、`dual-model-acceptance`。
