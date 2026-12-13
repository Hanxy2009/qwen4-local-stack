---
name: qwen4api-gateway
description: 本地工作站本地 Qwen4 统一 API 网关（:18805，FastAPI）：API Key 协议、三桶 token 账本+云端计费当量、自动上下文压缩、多模态、/system/status（含 MSI 电源/显存/忙闲）。含统一度量衡口径与全部踩坑。触发：调本地 qwen4 API、套餐 vs 本地成本对比、给子代理/工具配 base_url。
---

# qwen4api-gateway：本地 Qwen4 统一网关（2026-12-07 版）

代码与数据：`C:\Users\WU\bin\qwen4api\`（qwen4api.py / weights.json / keys.json / admin.key / usage.jsonl）。
后端：MSI Strata :8085（见 skill `strata-local-llm`）。完整协议：`docs/qwen4api-protocol.md`（已上云）。

## 为什么存在（口径结论，别重新调研）
- 云端套餐按 **fresh_input + cached_input + output(含reasoning)** 三桶加权计量（智谱官方公式
  `积分=(in×系数+cache×系数+out×系数)/10000`；GLM-5.3-Flash=2.3/0.56/8；百炼 Token Plan 权重≈1:0.1:6；
  qwen4-max 按量 10/30 元/M、显式缓存创建 125% 命中 10%）。
- ZCode 实测（本地会话库 44592 请求）：单次请求平均 in 24万-39万、out ~800，**in:out=100-500x**，
  缓存占输入 96-98%；活跃会话 **255万-1088万 token/h/会话**。→ 只按输出估套餐用量（如 4并发×100tok/s=
  144万/h）会低估 2-3 个数量级。
- 本地 Strata 账本同构：/metrics `prompt_read=fresh、reused=缓存、output_tokens`（含 reasoning，
  实测 completion 44 含 reasoning 41）；`drafts_*` 是投机内部量不计账；`total_slots=1` → 本地并发≠吞吐倍增。

## 启动/接入
```bat
python C:\Users\WU\bin\qwen4api\qwen4api.py serve --port 18805    :: 常驻豁免进程
python C:\Users\WU\bin\qwen4api\qwen4api.py key add <名> [日上限]  :: 明文只显示一次
```
OpenAI SDK 直接设 `base_url=http://127.0.0.1:18805/v1`，密钥填 `key add` 返回的 q4a- 字符串；
文字+图片：content 数组 `{"type":"image_url","image_url":{"url":"data:image/png;base64,..."}}`。

## 端点速查
- GET /health（免鉴权）| GET /v1/models（容量/档位 128k-256k-1m/思考强度/模态/计费模型）
- GET /system/status（上下文容量与结构、RAM/VRAM、**msi.power/busy**、engine.totals 三桶账本）
- POST /v1/chat/completions：body 可加 `"x_qwen4api":{"compress":"auto|off|force","threshold_tokens":N,"keep_tail":6}`；
  响应多 `qwen4api` 键（非流）；流式末尾也会发 `data: {"qwen4api":...}` 统计帧，**frontdoor 已过滤，不转发给 OpenAI 客户端**。
  `qwen4api` 键含：`context`（压缩前后估算）、`buckets`（三桶）、`equivalents`（7 preset 当量+
  weighted_input_equiv=in+0.1cache+3out）、`queue_ms/total_ms/backend`；直连 qwen4api 的流式末尾仍有 qwen4api meta，经 frontdoor/portal 时不透传。
- 压缩：估算>CAP−max_tokens−4096 时保 system+尾 6 条，中段用模型折叠成一条摘要；失败原样透传。
- GET /v1/usage?window=today|7d|all；POST /v1/keys（admin，X-Q4a-Key 头）。

## 坑表（2026-12-07 实踩）
- **docstring/字符串写 `C:\Users` 触发 `\U` unicode 转义 SyntaxError** → 模块 docstring 一律 r"""。
- **Git Bash printf 的 `\\f` 会被二次转义成换页符**、中文 JSON 过 shell 变 GBK → 跨机脚本一律 Write 文件后
  `ssh "set PYTHONUTF8=1&& python -" < file`，CLI 输出用 ensure_ascii=True。
- **Strata 无 /tokenize（404）** → 估算器：CJK 1字≈1tok、其余 3.6 字符≈1、每消息 +4、每图 512；
  待用 usage 实测校准（v0.2）。
- 621 驱动已锁 NVAPI tach/电压接口（qi 返回空）、nvml.dll 无 GetGpuVoltage → 转速/电压只能看 NVIDIA 浮窗；
  NVML 有 fan_pct 66%（≈浮窗 2000RPM）。
- PDH：ctypes 直调 PdhGetFormattedCounterValue 对 GPU Adapter Memory 返 0xc0000bbd →
  **用 .NET PerformanceCounter 且实例名运行时 GetInstanceNames()[0] 枚举**（硬编码 LUID 大小写/换卡即失效）。
- 1×1 小图上游 400（最小分辨率），测试用 ≥300×300。
- MSI 关机时 /system/status 约 10s 降级返回（msi.power=off/unreachable），属正常。
- 上游重启窗口 422/502 瞬态：已内置退避重试一次（同 msi_subagent 纪律）。

## 待办（v0.2）
token 估算校准回写、daily_equiv/rpm 拦截 429、档位切换端点（走 msi_subagent 纪律）、
推理类端到端用例复跑（`workspace tools/q4a_selftest.py`，等 GPU 空闲且用户放行）、LAN 防火墙限段。


## 2026-12-08 晚：selftest 10/10 + 估算校准实测（用户放行 GPU）
- `tools/q4a_selftest.py` 端到端 10 用例全 PASS（health/models/status/chat非流/buckets/chat.stream(21帧+meta)/multimodal(300x300答"红色")/compress/usage/keys越权403）。
- **估算校准实测**：1143 字重复中文 → 估算 1152 tok vs 上游实测 624 tok（**高估 ~85%**；重复文本 BPE 合并，实际 ≈1.8字/tok）。v0.2 回写系数：CJK 动态 0.55~1.0（重复内容取低）。
- key 用法定版：keys.json 只存 sha，明文仅 key add 时一次；selftest 走 `.selftest_key` 文件（gitignore）。
- 多模态用例图必须 ≥300×300（1×1 上游 400）。

## 2026-12-12 P0 Frontdoor :18807（对外 OpenAI 兼容入口）
- 代码：`C:\Users\WU\bin\qwen4api\frontdoor.py`；说明 `P0_frontdoor_README.md`；开源复用 `P0_开源复用笔记.md`；自测 `p0_smoke.py`（30 项，`RESULT PASS`）。
- 启动：`python frontdoor.py serve --port 18807`；`start_services.py` 会补 18805/18806/18807；Startup `qwen4_services.vbs` + supervisor 每 5min 探活。
- key：`frontdoor.py key add <name> --models dsf,qwen4 --rpm 60 --daily 1000 --cost 20`；keys 只存 sha；明文只显示一次；`key list/revoke`；默认 key 在 `default.key.txt`（勿外传）。
- 端点：`/health`（免鉴权）、`/v1/models`、`/v1/chat/completions`（stream/non-stream）、`/v1/usage`、`/v1/admin/keys`（X-Admin-Key，不含 sha）。
- 模型：`dsf`→example-upstream `deepseek-v4.1-flash`；`qwen4`→qwen4api:18805；`auto`→dsf；DSF 503/504 且 key 允许时回退 qwen4（`X-Adapter: qwen4`）。
- 错误码：401 missing/invalid/revoked；403 模型越权；429 RPM/日请求/成本/上游（均带 Retry-After，日/成本为距次日 0 点秒数）；400/413/503/504；OpenAI 信封 + `X-Request-Id`。
- 配额：每 key `models/rpm/daily/max_cost_yuan`；**同一锁内检查+预扣**，按实际 usage 结算退差；并发 cap 只够一个时实测 `[429,200]`；usage 写 `frontdoor_usage.jsonl`。
- 坑：DSF/Qwen 都是 thinking，`max_tokens` 太小会正文为空（默认 2048/1024）；中文 body 过 Git Bash 可能变 GBK（客户端用 `-d @utf8.json`）；冷启动 5–8s 才 listen；上游 401/403 统一 503（不误导用户 key）；日计数尝试即计数、上游失败不退（设计选择）。

## 2026-12-12 每日巡检与 08:00/10:00 进度检查
- 计划任务（每日）：`WP_DailyCheck_0645` / `_0800` / `_1000` 跑 `python C:\Users\WU\bin\qwen4api\daily_check.py --slot HHMM`；`WP_AgentCheck_0800` / `_1000` 在 08:05/10:05 跑 `agent_check.py --slot`。
- `daily_check.py`：补 WU 18805/18806/18807 → 跑 supervisor（06:45 跳过）→ MSI 可达/引擎/arena → 台账>20min 且无 runner 触发 RunnerD → feed/frontdoor → 08:00/10:00 引擎在线跑 `p0_smoke.py`；写 `C:\Users\WU\bin\logs\daily_check_YYYYMMDD_HHMM.json` + `daily_check.log`。
- `agent_check.py`：仅当报告有 WARN 或 smoke=FAIL 时启动 headless `zcode -p ... --mode yolo`（读报告→按 runbook 修复→写 `agent_check_HHMM.md` 并上云）；无 WARN 不烧 token。
- 纪律：不重启 MSI/<phone>；23:00-06:40 禁 WOL；MSI 离线且窗口允许才 `msi_heavytask.py --no-autoshutdown "echo boot"`；引擎 down 用 ssh 触发 `StrataServeKeep`；不杀用户进程。
- 已知：08:00 的 `p0_smoke` 会临时改 frontdoor_config 做 fallback 注入，P0 阶段 frontdoor 无生产流量；P1 起应改用独立测试端口/配置。

## 2026-12-12 双车道常驻与测试窗口
- **常驻双车道**：`WP_WU_RunnerD_5min` 动作改为 `runner_dual_loop.bat` → `runner_dual_wu.py --loop`；批间只隔 3s，`ab_running.flag`/`runner.stop` 出现后退出当前批次；serve 掉线时原地等（30s 轮询），MSI 一恢复即接上。
- **登录即拉**：Startup `runner_boot.vbs` → `runner_boot_wait.py`（非自动开机日跳过；其余日期直接 `/run WP_WU_RunnerD_5min`）。WU 09:00 重启后不再等 5 分钟节拍。
- **supervisor**：serve up 且无 runner 且台账>3min → 立即触发；卡死判定阈值 15→30min（防误杀长卡）。
- **测试压缩**：`orch_smoke_test.py` 截止从 40min→10min（09:20 跑，暂停生产 ≤10min，结束 qwen4tasks 自动 resume）；`war_game_test.py` 09:40 只跑 node 测试，不占推理槽；`WP_DailyCheck` 08:00/10:00 用 `p0_smoke.py --no-qwen` 轻量模式，不抢 2 个推理槽。
- 日志：`runner_dual_wu.log`（LOOP start/serve down/BATCH_DONE）、`C:\Users\WU\bin\logs\runner_boot.log`。

## 2026-12-13 auto 模式：DSF 管理员 + Qwen4 执行

- `frontdoor_config.json` 新增 `adapters.auto`（max_context=1048576）+ `routes.auto=auto`；旧 key `dsf,qwen4` 即可用 auto。
- 第一段 DSF `auto_plan`：理解/拆解/排队报告/多模型咨询标记，不写正文；第二段 Qwen4 `auto_worker` 用 task_brief 执行。
- 非流返回 `【管理员 DSF】...【Qwen4 执行】正文` + `auto.plan/usage/context_window`；流式先发 DSF 前缀 SSE，再透传 Qwen token（headers 0.5s、前缀 5–10s）。
- 1M 是网关契约；Strata 当前仍 128K tier，真 1M 需切 k8v4，本轮未切。
- 实测：auto 流前缀含“上下文1M/排队忙”；Qwen 单槽被 38K/90K prompt 占用时非流 50–69s，属排队不是 auto 故障。
- A5 白本 b1u1 30 词：`C:\Users\WU\.zcode\workspace\baiben_auto_test\build_a5.py` → 4 页 14.8×21cm，30 词，omni 第1/2页 PASS；Qwen 空闲后 auto 生成 756 字摘要并重建，omni 第1/2页 PASS；验收 PASS。
- 文档 `Qwen4_Auto模式_20261213.md`；memory `qwen4-auto-mode.md`。

## 2026-12-12 公网 Agent Portal（/qwen4）+ Tailscale Key 管理页（陌生环境只给网址+key）
**目标**：把「文档 URL + API key」发给任意陌生 agent，即可用 OpenAI 兼容接口连本地 Qwen4 / DSF，无需 Tailscale、无需内网地址。

**线上地址**
- 文档：`https://wu-<pi-node>.<tailnet>.ts.net:8443/qwen4/docs`
- Base URL：`https://wu-<pi-node>.<tailnet>.ts.net:8443/qwen4/v1`
- Key 管理（仅 tailnet）：`https://wu-<pi-node>.<tailnet>.ts.net:10001/`（手机连 Tailscale 打开）
- 模型：`qwen4`（本地 MSI）/ `dsf`（DeepSeek-Flash）/ `auto`

**真实链路（2026-12-12 实测）**
`Funnel 8443 → 游戏 node :8092 → /qwen4 反代 → portal :8097 → frontdoor :18807 → qwen4api :18805 → MSI Strata :8085`
Key 页：`tailnet :10001 → keypage :8098`（只绑 127.0.0.1）。
- **实际游戏文件是 `C:\Users\WU\rw-server\server\server.js`（v5.3.1-online，`RW_PORT=8092`）**；`server-stack\rw-online*` 两份是旧拷贝，改错不生效。备份 `server.js.bak_qwen4_20261212`。
- 反代插在 `serve()` 的 OPTIONS 之后：`/qwen4` 301→`/qwen4/`；`/qwen4/*` strip 前缀后 `http.request` 到 8097。SSE 检测 `content-type: text/event-stream` 后：删除 `content-length`/`content-encoding`，加 `Cache-Control: no-cache, no-transform` 与 `X-Accel-Buffering: no`，`writeHead` 后 `flushHeaders`，再 `pres.pipe(res)`；请求/连接错误销毁上游，不缓冲。
- `portal.py` 绑 `127.0.0.1:8097`；`FastAPI(docs_url=None, redoc_url=None, openapi_url=None)`，否则自带 Swagger 抢 `/docs`。
- `keypage.py` 绑 `127.0.0.1:8098`；8095=CloudGate、8096=玩客云云盘，均不可占用。
- 自愈：`start_services.py` 覆盖 18805/18806/18807/8097/8098；Startup `qwen4_services.vbs` 登录拉起；supervisor 5min 探活已加 8097/8098；游戏由 `rw-server-autostart` → `start_server.ps1` 拉起。
- 安全边界：portal 只暴露 `/docs`、`/health`、`/v1/*`；`/v1/admin/*` 403；公网 `/qwen4/api/keys` 404；key 明文只在创建时一次；keypage 仅 tailnet。

**验收基线（可复用）**
- 公网 `/qwen4/docs` 200 9012B；`/qwen4` 301→307→docs；`/qwen4/v1/admin/keys` 403；`/qwen4/api/keys` 404。
- 新建 key → `GET /qwen4/v1/models` 200（qwen4/dsf）；`qwen4` 非流式约 1.5s 返回 OK；`dsf` 约 2–3s；stream 127 chunks 且 `[DONE]`；usage 200；bad key 401；revoke 后立即失效。
- 手机 390px：docs/keypage `scrollWidth==390` 无横向溢出；复制用 `textContent`（`innerText` 会把软换行带进 URL）。

**坑**
- `/qwen4` 必须 301 到 `/qwen4/`，否则 portal 的相对 `docs` 重定向会落到游戏根。
- 重启游戏 node 会清空内存房间（`rooms:0`）；只改 `/qwen4` 段，别动其他路由。
- Qwen4 冷/忙时首次请求可能 47s 后 503（WinError 10060），重试即好；health 3s 探针会短暂 `up:false`，不代表通道坏。
- `qwen4api` 直测中文 body 必须用 UTF-8 文件/Python httpx；Git Bash `-d '中文'` 会 GBK 400。

## 2026-12-13：P1 预检 / 硬件采样 / Qwen4 收尾 / Token 账本

**文件**：`p1_metrics.py`（硬件/token/计价）、`p1_orchestrator.py` 的 `preflight_admin`、`closure_task`、`_sample_hw`、`run_request`。

- 请求流程：`queue → preflight → plan → execute → verify → synthesize → hardware → closure → final`。
- 预检：`qwen4api /system/status` 取功率/温度/GPU/显存/decode/上游，DSF 输出 2–3 行；`preflight` 事件带 `hardware` + `note`。
- 采样：`_sample_hw` 每 5s 一次，`hw_summary` 汇总 avg/min/max；采样失败不阻塞。
- 收尾：Qwen4 输出 ≤12 行四段（硬件、问题原因、下轮避免、可复用 skill）；失败 fallback。
- Token 账本：`call_frontdoor(usage_acc=...)` 记录每次调用的 `prompt_tokens`、`cached_tokens`、`completion_tokens`、`reasoning_tokens`；`build_usage_report` 分 `qwen4_local` / `deepseek`，按 DSF 峰谷价算实际成本、云端等价、电费、净省。
- final 字段：`preflight`、`hardware`、`closure`、`usage`；`answer_full` 追加「收尾复盘」「Token 使用」。
- **坑（已修）**：`by_group` 初始化用 `**t` 后又累加，导致组行 token 翻倍；必须从零计数。真实 `orch_173a6e6cdc6c` 复算 Qwen 1374/1073、DSF 764/208、总 3419、本地 71.6%。
- **坑**：P1 的 Qwen 与 runner/子代理共用 qwen4api 单槽；`/health.queue_busy=true` 时 P1 可能长时间停在 worker，P1 position 不代表全局排队。
- **坑**：P1 启动 import 约 12s，`/api/chat` 的 `/run` 若在启动后立即调用会 ConnectError；等 `/health` 200 再发。
- **健壮性（2026-12-13）**：`hw_snapshot` 对 `/system/status` 2 次尝试，超时返回 `status_timeout`（勿写成 upstream_down）；预检遇到超时固定说“采样超时、任务可继续、收尾复核”。`hw_summary` 过滤 0W/0MB 样本并给 `valid_samples/errors`。`closure_task` 对 502/503/504 重试 3 次（10/20s），仍失败才 fallback。
- 超时分支回归 `orch_e41fdf46617f`：`P1_QWEN_STATUS` 指死端口 + `/health` 正常 → `upstream_up=true,error=status_timeout`，preflight 不再误报；`P1_QWEN_STATUS`/`P1_QWEN_HEALTH` 是测试注入点。

## 2026-12-13：Qwen4 harness（skill/memory 检索）

- 文件 `C:\Users\WU\bin\qwen4api\qwen_harness.py`；索引 303 skill（本地+官方插件去重）、8 memory；ASCII 词+中文 bigram+同义词桥+IDF；skill≥4.0、memory≥2.0 才注入。
- 注入预算：top 2 描述 + top 1 命中段落/坑表（≤2KB）+ top 2 memory（各 1.2KB），总 5–6KB；无命中返回空串（简单任务零开销）。管理台 `include_body=False`。
- P1 `run_worker` 与管理台 `admin_system(query)` 共用；`artifact_ready.harness_chars` 可验收。
- 开关 `P1_HARNESS=0` / `QWEN_HARNESS=0`。
- 坑：阈值太低会把 `knowledge-explainer` 注入“计算 2*3”（误命中“一句/句话/过程”），已加 stoplist 并把 skill 阈值提到 4.0；memory 必须排在技能正文前，否则被正文截断；同名插件多版本要去重。
- 离线 `p1_harness_eval.py`：10 条标注 recall@1=9/10、recall@3=10/10；负例 0 命中。10 条只是 smoke，未达咨询建议的 30 条。
- 限制：Qwen 无工具回路，skill 只作知识/格式参考；不能宣称“已执行 skill 里的命令”。

## 2026-12-13：受控 Tool / 长命令 Job / 任务让出

- `qwen_tools.py`：`read_file/list_dir/grep` 只读 `C:\Users\WU\.zcode\workspace`，拒绝密钥路径；`run_command` 白名单 `npx tsc`/`npx vitest`/`python -m py_compile`/`git status|diff|log|show`，`shell=False`，拒绝 `; & | < > ^`；`job_start/job_status/job_list/job_wait`，日志落 `qwen4api/qwen_jobs/`。
- P1 `call_frontdoor` 支持 `tools` + `tool_calls`；`run_worker` 最多 4 步；`job_start` 后 `asyncio.to_thread(job_wait)`，等待期间不占 Qwen 槽；P1 请求级 `EXEC_LOCK` 改 `_NoLock`，短任务可在长 job 等待时继续。
- 管理台 `GET /api/jobs` + 维护页 Job 表；DS 对话/每小时值班含 jobs；planner 支持 1–4 子任务 + deps 拓扑排序。
- 实测：`orch_11901546e6e2` tsc job exit 0；`orch_aa33e65f887c` 并行完成；`orch_b40aa0a76d01` read_file 精确输出 `ALPHA-TOOL-OK`。
- 坑：Windows `npx` 是 `.cmd`，CreateProcess 不能直接跑；用 `node.exe + node_modules/npm/bin/npx-cli.js`，不要用 `cmd /c`（引号/注入面）。
- 限制：job_wait 默认 300s；不是回合中抢占；P1 重启会留 stale job。
- 开关：`P1_TOOLS=0` / `P1_JOB_WAIT_S`；工具白名单只覆盖 TS/Python 编译类。

## 2026-12-13 管理台体验/维护修复

- DSF 输出：`/api/dsf_cards` 只回卡片索引（~31KB），点卡拉 `/api/dsf_detail/{id}`；UI 按项目/日期卡片 + 对话气泡。旧 `/api/dsf_outputs` 仍保留全量但不再默认用。
- 请求详情改 modal；聊天加 typing + 90s 超时；简单队列/功率/温度/job 问题走本地快照快答（~0.55s），复杂问题走 DSF。
- 前端 GET 内存缓存 8s + localStorage 5min；tab 20s 内不重复拉取；维护 compact 18KB。
- 维护：`qwen_hourly_ops` 高温降频 guard（temp≥78 且 SM<2000 → 阻止 job_start 20min；正常两次解除）、stale job 停止、近 1h failed 检查；维护页显示 guard、含自愈按钮。
- 实测：390px 全栏 `scrollWidth=390`；DSF 56 卡；请求/DSF modal 可开；快答 551ms；巡检 #19 保存。
- 坑：旧失败（TypeError dict+str）是修复前历史，不应每小时重复报；`recent_failed` 只取近 1h。
- **7天分析→决策→执行**：`qwen_hourly_ops.py` 默认读近 7 天 perf/维护/P1/job，DSF 先分析再从 `candidates` 选动作（observe/thermal_guard_on/off/stop_job/mark_stale_p1/strata_keeper），不再先执行硬规则；`--no-fix` 只分析。
- 报告新增 `analysis_json/skills_json/planned_json/applied_json`；每次追加 `qwen4api/maintenance_cases.jsonl`，skill 用 `qwen4-maintenance-playbook`。
- 实测报告 #22：30 个 7 天采样、降频 9 次、高温 7 次；DSF 判 observe，planned/applied 各 1，skills 两项。

## 2026-12-12 深夜：Qwen4 API 管理台 / 队列客服 / 每小时值班

**入口不变**：`https://wu-<pi-node>.<tailnet>.ts.net:10001/` → keypage `127.0.0.1:8098`，根路径已改为管理台；Keys 在同一页标签。

- 文件：`qwen_admin_ui.py`（单页 UI）、`qwen_admin_ops.py`（队列/请求/DSF 输出/维护/对话路由）、`qwen_hourly_ops.py`（每小时值班）、`keypage.py`（挂 router + 根页面）。
- 管理台标签：队列/客服、请求、DSF 输出、维护、对话管理员、Keys；390px 无横向溢出，markdown 表格/代码块、details 折叠。
- 队列：P1 DB 活跃 requests 按 created_at 排 position；最近 completed 中位时长（默认 90s）算 ETA；`/api/support` 让 DSF 按快照答“第几/前面几个/多久放行”。`requests.project` 新字段，`/run` 标 `chat-dispatch`。
- DSF 输出：P1 plan/verify/final 事件带 `reasoning`/`dsf_reasoning`（`call_frontdoor(meta=True)`），按 project/request 分组；维护报告和对话也存 reasoning，UI 折叠展示。
- 每小时：`WP_HourlyPerf` :05（从 Disabled 改 Ready）+ `Qwen_HourlyOps` :10（pythonw 静默）；`qwen_hourly_ops.py` 读 qwen4api `/system/status` + 最新 perf + P1 1h 统计，DSF 写报告；安全自愈 WU 服务/P1/StrataServeKeep，不重启 MSI。
- `start_services.py` 增加 18808 P1 自启。
- 坑（2026-12-13 已修）：qwen4api SSE 末尾多 `data: {"qwen4api":...}`，ZCode Zod 因缺 `choices` 报 `AI_TypeValidationError`/`TerminalStreamChunkError`；frontdoor `_sse_client_frame()` 只放行含 `choices`/`error` 的帧，`do_stream` 首个 `[DONE]` 即收口。8092 反代 SSE 必须纯 pipe + 去 Content-Length/压缩/缓冲。
- 坑（2026-12-13 已修）：`auto` 在 DSF planner/排队期间没有 SSE 字节，ZCode 约 20s 空闲超时后 `Fetch.onAborted: terminated`；`auto_stream` 现在先发 `: keep-alive`，planner/worker send/逐行读取都用 `_heartbeat_wait`/`_iter_lines_with_heartbeat` 每 5s 发注释帧；公网 auto+tools 实测 62s 仍活。
- 客服只基于快照；实时功率走「维护→立即巡检」；`/run` 只创建编排，不采样。
- 验收：首页 200、390px `scrollWidth=390`；队列两条 position 1/2 ETA 90/180s；客服回答第 1 位/90s；chat `reasoning_len=748`；值班报告 #1-#3；DSF 输出/维护/对话截图见 `qwen4api/admin_*.png`。
