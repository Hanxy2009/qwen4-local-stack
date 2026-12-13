# Qwen4 Local Stack · 本地 Qwen4 全栈（网关 + 运维 + Agent 配置 + 悬浮窗设计）

把一台 Windows 工作站上的本地大模型（Qwen4-35B-A3B，GGUF 量化）变成 **OpenAI 兼容 API → 虚拟 Key 网关 → 双车道调度 → 无人值守运维** 的完整自用栈。本仓库开源除模型权重外的全部自研配套，附带真实硬件与实测数据，方便后来者直接抄作业。

> 悬浮窗（monitor）源码与运行环境在推理工作站上，本仓库先开源其**设计文档**（`skills/qwen4-monitor-ui.md`），源码文件后续补入 `monitor/`。

## 核心架构

```
ZCode Agent 主循环（DeepSeek 主代理，云）
   │  派发（qwen4_route.py 按 prompt 体积/强度分流）
   ├── fast → qwen4-runner 子代理（机械命令任务）
   ├── deep → qwen4-local 子代理（分析/改写/多文件）
   │        │
   │        ▼
   │  qwen4-portal 网关（frontdoor :8090）
   │     ├── 虚拟 Key：hash 存储 / RPM+日配额 / 预扣预算 / 模型白名单
   │     ├── adapters：dsf(云) / qwen4(本地) / auto(DSF 规划 + Qwen4 执行)
   │     └── OpenAI 兼容 /v1/chat/completions + SSE 流式透传
   │        │
   │        ▼
   │  推理服务 llama-server :18805（Qwen4-35B-A3B UD-IQ4_XS，128K ctx）
   │
   └── 运维管理员（DS 驱动）：daily_check / hourly 巡检 / 维护案例库
```

## 硬件与实测数据（抄作业重点）

| 项 | 值 |
|---|---|
| 推理硬件 | 单卡 RTX 4090 48G（推理工作站），模型完全显存内 |
| 模型 | Qwen4-35B-A3B **UD-IQ4_XS**（ Unsloth 动态 4-bit 量化，MoE A3B） |
| 运行时 | llama.cpp `llama-server`，`-c 131072`（128K），`-fa`（FlashAttention） |
| 上下文槽位 | **3266 slots**（128K 下 KV cache 实测可并行窗口） |
| decode 速度 | **~58.8 tok/s**（单请求、128K 配置下）⚠️ 不要盲目调 `--parallel 2` / `--batch` / `--ram-experts-gb`——实测会把槽位掉到 <3266、decode 掉到 58.8 以下 |
| 首包延迟 | 25s 量级（thinking 模型，reasoning 无法真正关闭）——**任务书写窄、稳定前缀、少工具才是实际提速点** |
| 上下文窗口 | 128K（provider 声明 131072；portal auto 适配器按 1M 契约做压缩） |
| 推荐强度 | 同一时刻 **1 个本地请求**（SLOTS=1）；双车道 = 本地 Qwen4 轨 ∥ 云 DeepSeek 轨真并行 |

### 实测冒烟记录（原文保留，敏感信息已占位化）

见 `ops/smoke_logs/`：P0 五轮冒烟（基础/1M 上下文/心跳/SSE 流式/超时）与 `ops/verify_report_p0_pass.md` 验收报告。

## 目录结构

```
├── gateway/                  # OpenAI 兼容网关
│   ├── portal.py             # :8097 门户（模型列表/文档/申请页）
│   ├── frontdoor.py          # :8090 主网关（虚拟 Key/配额/路由/SSE）
│   ├── qwen4api.py           # :8089 任务 API（任务队列/结果）
│   ├── qwen4_route.py        # 路由分流器（fast/deep/cloud）
│   ├── qwen4tasks.py         # 任务模型与队列
│   ├── qwen_harness.py       # 调用外壳（重试/超时/统计）
│   ├── qwen_admin_ops.py     # 管理台后端（ops API）
│   ├── qwen_admin_ui.py      # 管理台前端
│   ├── qwen_tools.py         # 工具调用适配
│   ├── keypage.py            # Key 申请/自助页
│   ├── config/
│   │   ├── frontdoor_config.example.json   # adapters/routes/fallback 配置样例
│   │   └── frontdoor_keys.example.json     # 虚拟 Key 结构样例（只存 sha256）
│   └── docs/                 # P0 设计文档 + 开源复用笔记（LiteLLM/New API 借鉴溯源）
├── ops/                      # 无人值守运维
│   ├── daily_check.py        # 日检
│   ├── hourly_agent.py       # 每小时巡检代理
│   ├── hourly_perf.py        # 性能采样
│   ├── agent_check.py        # Agent 产物检查
│   ├── p0_smoke.py           # P0 冒烟套件
│   ├── runner_boot_wait.py   # runner 启动等待
│   ├── mk_qwen_task.ps1      # 建任务脚本
│   ├── qwen_hourly_ops.py    # 小时级运维编排
│   ├── smoke_logs/           # 实测冒烟输出（脱敏）
│   └── verify_report_p0_pass.md
├── agents/                   # Agent 上下文配置（子代理系统提示）
│   ├── qwen4-local.md        # 分析/改写子代理
│   └── qwen4-runner.md       # 机械命令子代理（窄工具）
├── skills/                   # 使用方法论（SKILL.md 单文件版）
│   ├── qwen4-local-dispatcher.md   # 接入与调度纪律
│   ├── qwen4-maintenance-playbook.md # 7 天运维流程
│   ├── qwen4-monitor-ui.md         # 悬浮窗 v4/v5 设计
│   ├── qwen4api-gateway.md         # 网关使用
│   └── msi-task-scheduling.md      # 无人值守排程
├── config/
│   └── provider_config.example.json # ZCode provider/模型规则结构样例
└── monitor/                  # 悬浮窗（源码待补，设计文档见 skills/）
```

## 快速开始

1. **推理服务**：在推理机上用 llama.cpp 起 `llama-server`（OpenAI 兼容端口，示例 `:18805`）
2. **网关**：`python gateway/frontdoor.py`（配置见 `gateway/config/frontdoor_config.example.json`，把 adapter 指向你的 llama-server）
3. **任务 API**：`python gateway/qwen4api.py`（可选，任务队列模式）
4. **冒烟**：`python ops/p0_smoke.py` 五轮验证（基础/长上下文/心跳/SSE/超时）
5. **Agent 接入**：把 `agents/*.md` 内容配成你的子代理系统提示，`config/provider_config.example.json` 展示了 provider/模型规则写法

## 设计决策（为什么这样做）

- **虚拟 Key 只存 hash**（借鉴 LiteLLM）：明文只在创建时显示一次
- **预扣预算**：先按估算 tokens 预扣，成功后按实际 usage 结算退差额
- **auto 适配器**：DSF 云模型做规划/理解，本地 Qwen4 做执行——云擅长的归云，本地免费的归本地
- **双车道真并行**：本地轨与云轨物理隔离，互不抢占；本地同时只跑 1 请求保 decode 速度
- **任务书窄化**：thinking 模型关不掉推理，把工具数、上下文、指令收敛比调参更有效

详细设计溯源（LiteLLM / New API / OpenAI 规范的借鉴点）见 `gateway/docs/P0_开源复用笔记.md`。

## 许可

MIT。模型权重遵循其原始许可（Qwen4 系列与 GGUF 量化发行版各自条款）。配置样例中所有密钥、域名、内网地址均已占位化。
