---
name: qwen4-local-dispatcher
description: 把本地 Qwen4-35B-A3B（MSI Strata）标准接入 ZCode：provider/模型规则、qwen4-local 子代理、DeepSeek 主代理调度；含模型列表修复与端到端验收脚本。触发：本地 qwen4、qwen4-local、DeepSeek 调度、msi-strata-qwen4、模型列表修复。
---

# Qwen4 本地模型 + DeepSeek 调度员（2026-12-12 实机定稿）

## 目标结构

- **主模型（调度员）**：`deepseek/deepseek-flash`，负责拆任务、裁决、汇总；`defaultModelSelection` 已指向它。
- **子代理（执行员）**：`qwen4-local`，模型 `msi-strata-qwen4/qwen4-35b-a3b-ud-iq4_xs`，7 个工具（Read/Write/Edit/Bash/Glob/Grep/TodoWrite），128K 上下文。
- 物理后端：MSI `<lan-ip>:8085` Strata（OpenAI 兼容，SSE，tool_calls 实测可用）。

## 配置真源

`C:\Users\WU\.zcode\v2\provider_config.json`（本地工作站；推理工作站在 `I:\AI\.zcode\v2`，别改错）。

### provider 规则

```json
{
  "providerId": "msi-strata-qwen4",
  "templateId": "qwen-token-plan-team-cn",
  "providerName": "Qwen4 本地（MSI Strata）",
  "enabled": true,
  "config": {
    "group": "standard-personal",
    "access": {"type": "api-key", "apiKey": "<Strata key，存 provider_config>"},
    "api": {"type": "openai-chat-completions", "baseUrl": "http://<lan-ip>:8085/v1"},
    "personalModelIds": ["qwen4-35b-a3b-ud-iq4_xs"],
    "modelOrder": ["qwen4-35b-a3b-ud-iq4_xs"]
  }
}
```

### 模型规则（必须写，否则推理档位报错/能力错）

```json
{
  "providerId": "msi-strata-qwen4",
  "modelId": "qwen4-35b-a3b-ud-iq4_xs",
  "config": {
    "enabled": true,
    "properties": {
      "contextWindow": 131072,
      "inputFormat": {"supportsText": true, "supportsImage": false, "supportsVideo": false, "supportsAudio": false, "supportsPdf": false},
      "supportsToolCall": true,
      "supportsJsonSchemaOutput": false,
      "supportsNativeWebSearch": false,
      "supportsMidConversationSystem": false
    },
    "optionSpecs": {
      "reasoningLevel": {"values": ["low","medium","high"], "map": "{\"reasoning_effort\": reasoningLevel}"},
      "maxOutputTokens": {"max": 16384, "map": "{\"max_tokens\": maxOutputTokens}"}
    }
  }
}
```

**模板会注入两个不存在的模型**：`qwen3.8-max` / `qwen3.8-flash`（来自 `qwen-token-plan-team-cn` 的 builtinModelIds）。必须加两条 `{enabled:false}`，否则模型列表里出现本地根本跑不了的条目。

### 默认调度员

```json
"defaultModelSelection": {"providerId": "deepseek", "modelId": "deepseek-flash"}
```

## 子代理定义

`C:\Users\WU\.zcode\agents\qwen4-local.md`：

```yaml
---
name: qwen4-local
description: 本地 Qwen4-35B-A3B 子代理（MSI Strata，128K，支持 tool_calls）...
color: orange
model: msi-strata-qwen4/qwen4-35b-a3b-ud-iq4_xs
thoughtLevel: medium
tools: [Read, Write, Edit, Bash, Glob, Grep, TodoWrite]
maxTurns: 30
injectAgentsMd: false
---
```

正文写 10 条执行契约（窄任务、清单、证据、失败换法、≤15 行、不联网、不改 memory/skill）。

## 验收（2026-12-12 全 PASS）

1. **provider 连通**：`provider/testModelConnectivity` → `{"success":true}`（qwen4 与 deepseek 各一）。
2. **模型列表**：仅 `msi-strata-qwen4/qwen4-35b-a3b-ud-iq4_xs`；context 131072 / maxOutput 16384 / reasoning low-medium-high / image=false；qwen3.8-max/flash 已隐藏。
3. **直接会话**：`session/create` 选 qwen4 → 必须再 `session/setThoughtLevel {thoughtLevel:"medium"}`；否则 `invalid_model_request: Reasoning level is required`。设置后 `model.request_completed`，SSE 返回。
4. **DeepSeek 调度**：主会话 `deepseek/deepseek-flash` 发“必须使用 qwen4-local 子代理” → 子会话 system prompt 显示 `msi-strata-qwen4/qwen4-35b-a3b-ud-iq4_xs`，输出 `QWEN4_DISPATCH_OK`。
5. **工具链**：qwen4-local 子代理 `Read` 读取 `qwen4_probe.txt` → tool state completed → 输出 `QWEN4_TOOL_OK`。

## 上下文预算（2026-12-12 晚新增，硬纪律）

- **服务端硬上限 131072**：`GET http://<lan-ip>:8085/health` 返回 `max_context=131072`（无需鉴权）。这是运行时事实，客户端写多大都没用。
- **典型 400**：`prompt (137618 tokens) leaves no room to answer in the context (131072)`——原因不是配置错，而是**长会话中途从 DeepSeek 切到 qwen4**，把已有历史整段带入；服务端不截断，直接 400。
- **纪律**：① qwen4 **只在新会话或子代理**里用，长会话（>100K）严禁切换；② 子代理单任务 prompt 控制在 **≤80K**（系统+工具注入约 40K，剥 128K 后留给任务约 80K）；③ 大文件不要贴，让子代理 `Read` 分段或用 `grep/tail` 取片段。
- **要更大窗口才改服务端**：512K 档实测可用（KV 3.98GB 引脚、专家驻留 5.78GB、decode 明显下降），1M 档全 SSD 流式（15.6 tok/s，仅批处理）。日常开发**保持 128K**。
- 客户端已把 `maxOutputTokens.max` 从 131064 下调到 **16384**（`~/.zcode/v2/provider_config.json`，2026-12-12），避免"输出预算吃光窗口"的配置；改前已备份 `provider_config.json.bak-qwen4ctx-20261212`。

## 效率路由（2026-12-12 深夜，GLM-5.4 裁决 A）

**结论**：选 A —— 单 Qwen 本地轨 ∥ DSF 云轨，两轨真并行；B 的“步边界让路”并入 Qwen 车道内部 fg/bg 规则；C（fast/deep 思考档）否决，因为 Strata 忽略 `reasoning_effort`，档位做不出快慢。

**实测事实**
- 命令型任务（“每步一条 Bash”）qwen4-local 每步 reasoning 只有 1–16，out 154–348；分析型 65–237。差别来自任务类型，不是 thinking 档位。
- 新建 `qwen4-runner`（Bash/Read/Glob/Grep，低思考、短提示）：同一 `python -c "print(6*7)"` 任务 input **2661**、output 31、reasoning 8，Bash 输出 42；qwen4-local 同类任务 input 6–10K。**收益来自窄工具/短系统提示，不是关思考**。
- qwen4api 两条并发请求实测都 200 但串行（38.5s / 15.3s）；但 qwen4api 的 SSE 末尾会多发一条 `data: {"qwen4api":...}`，ZCode AI SDK 报 `AI_TypeValidationError`，所以 provider 暂回直连 Strata；要用 qwen4api 当单飞门，先把该 meta 改成注释或删除并重启 qwen4api。
- monitor/runner：`agent_lanes.SLOTS=1`，`agent_loop2` 进程门 `>=1`、等待 4h；已部署 MSI，未重启。

**路由表（按序命中即停）**
1. 视觉/联网/严格 JSON Schema/上下文 >90K/凭据/不可逆/终审 → DSF。
2. 判断型（复核、设计取舍、跨文件推断）→ DSF。
3. 机械型（按清单施工/批量改写/格式校验/摘要）且前台 ≤8 步、后台 ≤30 步 → Qwen。
4. 机械型但前台 Qwen 门排队 ≥2 → DSF；后台继续排。
5. Qwen 返回 `BLOCKED`、同调用失败 2 次、超预算 → `STATUS: ESCALATE`，带 artifact 升级 DSF。

**工具**
- `C:\Users\WU\bin\qwen4api\qwen4_route.py --prompt "<任务>" --chars N --intensity low|normal|high|background`
  → `{lane: fast|deep|cloud, agent, model, reason, health}`。
- `fast→qwen4-runner`、`deep→qwen4-local`、`cloud→DSF/主代理自己做`。
- 硬纪律：Qwen 同一时刻只派 1 个；本地 Qwen ∥ 云 DSF 可以，两个 Qwen 不可以。

## 坑

- **`Reasoning level is required`**：qwen4 模型创建时必须带 reasoning；桌面 UI 选模型一般会带 defaultLevel，脚本 `session/create` 要显式 `session/setThoughtLevel`。
- **agent 快照**：`~/.zcode/agents/*.md` 在会话启动时快照；新建/修改后要**新会话**才生效（桌面可重开）。
- **provider 配置可能被运行中的 ZCode 回写**：改前备份 `provider_config.json.bak-...`；改后确认 mtime/内容，必要时退出桌面再改。
- **模板 builtinModelIds 会污染列表**：必须用 `providerModelRules` 的 `enabled:false` 压掉。
- **Strata thinking 无法真正关**：`enable_thinking:false`/`thinking.disabled`/`reasoning_effort` 都被忽略，reasoning_content 恒有；不要承诺“关思考”。
- **本地首包慢**：40K 系统+工具注入时约 25s（prefill ~2K tok/s）；子代理任务应写窄、少注入。
- **不要在 Git Bash 里用 `curl -d '中文'`**：会 GBK 400；用 Python/UTF-8 文件。

## 验证脚本

`assets/probe_qwen4.mjs`：改 `WS`/路径后运行，依次做 provider 连通、模型列表、DeepSeek→qwen4 子代理派发；`assets/README.md` 有输出判据。

## Qwen4 门户（2026-12-13 新增，推荐接入面）

- **Base URL**：`https://wu-<pi-node>.<tailnet>.ts.net:8443/qwen4/v1`（Tailscale 内网/已连 tailnet 可直连；文档 `/qwen4/docs` 可公开转发）
- **模型**：`auto`（默认，DSF 优先、失败回退 Qwen4）/ `qwen4`（本地 MSI）/ `dsf`（云端 DeepSeek-Flash）。三者均实测 `tool_calls` 可用。
- **ZCode 配置**：provider `qwen4-portal`（`provider_config.json` 的 providerOrder/providerRules/modelConfigRules 三处），`defaultModelSelection = {qwen4-portal, auto}`；模板注入的 `qwen3.8-max/flash` 已 `enabled:false`。改完需重启 ZCode 生效。
- **配额/错误**：429 按 `Retry-After`；401 key 失效；403 该 key 未授权此模型；413 上下文过大；503/504 auto 自动回退。每个响应带 `X-Request-Id`，报障带上。
- **用量**：`GET /v1/usage?day=YYYY-MM-DD`；模型列表 `GET /v1/models`；健康 `/health` 免鉴权。
- **thinking 预算**：qwen4 至少 1024、dsf/auto 至少 2048 max_tokens，否则 reasoning 吃光预算正文为空。
- **不要**把 key 写进 skill/memory/文档，只存 `provider_config.json`。
- **公网 8443 已支持 `stream:true`**（2026-12-13 晚修复）：8092 反代为 SSE 纯管道，`curl -N` 可逐帧收 `data:`，tools 流式返回 `tool_calls` 分片。`auto` 在 planner/排队期间每 5s 发 `: keep-alive`，避免 ZCode 约 20s 空闲超时（`terminated`）；公网 auto+tools 实测 62s 仍活。历史 502 是入口反代缓冲；本地 `:8097/v1`、`:18807/v1` 同样可用。若再遇 502，先查 8092 进程与 `/qwen4/health`。
- **文档源**：`<stack-dir>/portal.py` 内嵌 `DOCS` 字符串；改后重启 `python portal.py serve --port 8097` 生效（改前备份）。2026-12-13 已重写为「选型表+参数预算+错误排查+流式（公网已支持）」版。

## 效率手册（2026-12-13 与 GLM-5.4 协商定稿）

**实测基线**（单卡墙钟）：1 卡/单 40–51min；2 卡/单 21–26min/卡；4 卡/单 8–28.5min/卡（简单批 7a=8.3，复杂批 7fg=28.5）。结论：合并摊薄固定开销，但 4 卡是上限。

**规则**
1. **每单 2–3 卡**（1–4 范围），改动 ≤8 文件；含 rounds/计分/计数逻辑的卡单独成单；读 >8 文件或写单 >10 分钟就拆。
2. **施工单=带锚点的补丁单**，必含 9 项：目标（一句可验收）/可改白名单/禁改区（含全部现有断言）/锚点表（`文件:行 + 符号名 + 现状片段`，行号仅辅助）/接线清单（每个需同步的调用点、计数断言、常量）/单一写入点/边界用例（0/1/最大）/验收命令/停止条件。
3. **必禁**：无锚点"相关位置"、多备选实现、"优化/完善"开放式目标、未核实符号名、改现有断言、读白名单外文件、整文件重写、qwen4 自选测试文件。
4. **验收固定**：`tsc` + **全量 154 快测**（约 3s，能抓到别处的计数断言），不只跑子集。
5. **流水线**：A 段施工时预写 B 段单（B 只依赖 A 声明为对外接口的签名）；A 验收 PASS 后 2 分钟内按符号名刷新 B 锚点再派发；A 回报到 B 开工 ≤7 分钟。
6. **路由**：锚点+目标可写清、≤3 文件 → runner；多文件逻辑 → local（medium）；纯接线/纯测试 → low；新模块>1 万 token 输出、同单失败 2 次、或需第二车道 → 云端。
7. **止损**：单卡 >40min、2–3 卡单 >75min → 中止拆单；同单验收失败 2 次 → 主代理自己出精确补丁，不再发 qwen4；"单与代码不符"出现 2 次 → 主代理核实符号。
8. **指标**：单卡墙钟中位数 ≤27min；2–3 卡单 ≤55min；首次通过率不低于当前基线；已知 7 类踩坑复发=0；白名单外读文件=0。
