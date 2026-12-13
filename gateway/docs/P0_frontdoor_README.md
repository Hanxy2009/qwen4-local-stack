# P0 Frontdoor（:18807）使用与验收说明

日期：2026-12-12　版本：p0　代码：`C:\Users\WU\bin\qwen4api\frontdoor.py`

## 1. 它是什么

对外 OpenAI 兼容入口：校验 API key → 选模型 → 调 DeepSeek-Flash（example-upstream）或 Qwen4（经 qwen4api:18805）→ 返回标准响应；带配额、预扣成本、请求 ID、usage 账本。P0 只做“直答 + 适配器骨架”，不做 DAG/编排（P1）。

## 2. 启动与自启

```bat
python C:\Users\WU\bin\qwen4api\frontdoor.py serve --port 18807
python C:\Users\WU\bin\qwen4api\start_services.py   :: 缺哪个起哪个（18805/18806/18807/8097/8098）
```

- Startup 的 `qwen4_services.vbs`（纯 ASCII）登录即拉起；supervisor 每 5 分钟探 18805/18806/18807/8097/8098，缺则 `start_services.py` 自愈。冷启动实测约 5–8s 才 listen，健康检查要重试。
- 健康：`GET /health`（免鉴权），返回两个 adapter 的 up/status/model。

## 3. Key 管理（明文只显示一次）

```bat
python frontdoor.py key add alice --models dsf,qwen4 --rpm 60 --daily 1000 --cost 20
python frontdoor.py key list
python frontdoor.py key revoke alice        :: 或 revoke k_xxxxxxxx
```

- 存储：`frontdoor_keys.json` 只存 sha256；`frontdoor_admin.key` 用于 `GET /v1/admin/keys` 的 `X-Admin-Key`（只读管理请求，仅本机；不用于推理请求）。
- 当前已生成默认 key：`C:\Users\WU\bin\qwen4api\default.key.txt`（勿提交/外传；用完可 revoke 重建）。

## 4. 调用

```bash
# 非流式（中文 body 建议写 UTF-8 文件，避免 shell 编码问题）
curl http://127.0.0.1:18807/v1/chat/completions \
  -H "Authorization: Bearer q4o-..." -H "Content-Type: application/json" \
  -d @req.json

# 流式
curl -N http://127.0.0.1:18807/v1/chat/completions \
  -H "Authorization: Bearer q4o-..." -H "Content-Type: application/json" \
  -d '{"model":"dsf","messages":[{"role":"user","content":"hi"}],"stream":true,"max_tokens":128}'

# 模型列表 / 用量
curl -H "Authorization: Bearer q4o-..." http://127.0.0.1:18807/v1/models
curl -H "Authorization: Bearer q4o-..." "http://127.0.0.1:18807/v1/usage?day=2026-12-11"
```

模型别名：`dsf` / `deepseek-flash` / `deepseek` → `deepseek-v4.1-flash`；`qwen4` / `qwen4-35b-a3b-ud-iq4_xs` → 本地；`auto` → DSF 管理员理解/排队报告后分配 Qwen4（1M 上下文上限；DSF 不写正文）。

## 5. 错误码（OpenAI 风格）

```json
{"error":{"message":"...","type":"...","param":null,"code":"...","request_id":"req_..."}}
```

| HTTP | code | 场景 |
|---|---|---|
| 401 | `missing_api_key` / `invalid_api_key` | 缺 key / 错 key / 已 revoke |
| 403 | `insufficient_scope` | key 不允许该模型 |
| 429 | `rate_limit_exceeded` / `quota_exceeded` / `upstream_rate_limited` | RPM / 日请求 / 成本 / 上游限流；**均带 `Retry-After`**（日/成本为距次日 0 点秒数） |
| 400 | `invalid_request` | JSON/messages 非法，或上游 400 |
| 413 | `context_too_large` / `request_too_large` | 估算超上下文 / body >2MB |
| 503 | `backend_unavailable` | 上游不可用/鉴权失败 |
| 504 | `upstream_timeout` | 上游超时 |

所有响应带 `X-Request-Id`；流式响应带 `X-Model`、`X-Adapter`；DSF 503/504 回退 Qwen 时响应带 `X-Adapter: qwen4`、`X-Fallback: qwen4`（回退目标也失败则 503 且带 `X-Fallback`）；上游中断时发一条 `data: {"error":...}` 再 `[DONE]`。

## 6. 配额与成本

- 每 key：`models`、`rpm`、`daily`（请求数/天）、`max_cost_yuan`（元/天）。
- **预扣 + 结算**：请求前按估算 tokens 预扣成本，成功后按实际 usage 结算并退回差额；并发下不会超支（实测两并发一 200 一 429）。
- 日计数/已用成本持久化到 `frontdoor_quota.json`（按日重置）；RPM 为内存滑窗（单节点）。
- 日请求计数在“尝试请求”时递增；上游失败/超时不退还（属设计选择：请求已消耗调度与配额）。
- usage 账本：`frontdoor_usage.jsonl`（ts/rid/key/model/usage/cost/ms/stream）。
- 价格在 `frontdoor_config.json` 的 `adapters.*.pricing`；**当前 DSF/Qwen 均设 0（example-upstream 价格待确认）**，填入后成本配额才按金额生效。

## 6.5 管理端点

- `GET /v1/admin/keys`：**仅本机**（127.0.0.1/::1）可访问，需 `X-Admin-Key: <frontdoor_admin.key 内容>`（常量时间比较）；返回 key 元数据（id/name/enabled/models/rpm/daily/max_cost/created/note），**不含 sha/明文**。无/错 admin key 或非本机 → 403。

## 7. 配置

`frontdoor_config.json`（首次运行自动生成）：
- `adapters.dsf`：base_url、api_key_file、model、timeout_s、max_context、default_max_tokens、pricing。
- `adapters.qwen4`：base_url（qwen4api:18805/v1）、`.selftest_key`、health_url。
- `routes`：模型别名 → adapter；`default_model`；`fallback_to_qwen`（DSF 503/504 时回退 Qwen，仅 key 允许 qwen4）。

## 8. 自测

```bat
python C:\Users\WU\bin\qwen4api\p0_smoke.py
```

覆盖：health/dsf up、401 缺/错 key、403 模型越权、413 大上下文、DSF 非流/流式、请求 ID、usage、RPM/日请求/成本 429+Retry-After、并发预扣（一 200 一 429）、revoke 401、admin 端点、DSF→Qwen 回退、Qwen4 路由、`/v1/usage`。预期 `RESULT PASS`。

- 日常 08:00/10:00 巡检使用 **轻量模式** `p0_smoke.py --no-qwen`：只测 key/错误码/DSF/配额，不占双车道推理槽；全量模式（含 Qwen/fallback）在需要时手动跑。

## 9. P0 边界与已知坑

- 未做：DAG 拆解、外部请求抢占、SSE `plan/progress`、原生 `/v1/orchestrations`、admin 写操作（add/revoke 仍走 CLI）。已做只读 `GET /v1/admin/keys`（仅本机 + X-Admin-Key）。
- DSF 是 thinking 模型：`reasoning_tokens` 会吃 `max_tokens`；默认 2048，客户端给太小会正文为空。Qwen4 同理（测试里 64 tokens 可能只出 reasoning）。
- 中文 body 经 Git Bash/cmd 可能被转成 GBK → 服务端按 UTF-8 解析失败（400）。客户端请确保 UTF-8（curl 用 `-d @file`）。
- `start_services` 启动后 2 秒内端口可能未就绪（实测需 ~3-5s），健康检查要重试。
- 单节点：RPM 在内存；多节点需 Redis（见复用笔记）。
- 日志不记录 Authorization/请求正文；上游错误截断 800 字返回，避免泄露上游 key。

## 10. 公网 Agent Portal（2026-12-12 落地）

- 文档（公开）`https://wu-<pi-node>.<tailnet>.ts.net:8443/qwen4/docs`；Base URL `https://wu-<pi-node>.<tailnet>.ts.net:8443/qwen4/v1`；Key 管理页（仅 tailnet）`https://wu-<pi-node>.<tailnet>.ts.net:10001/`。
- 链路：Funnel 8443 → 游戏 node `:8092`（`C:\Users\WU\rw-server\server\server.js` v5.3.1）→ `/qwen4` 反代 → `portal.py :8097` → frontdoor `:18807`。
- Key 页：`keypage.py :8098`（只绑 127.0.0.1，由 `tailscale serve --https=10001` 暴露）；新建/撤销走 frontdoor CLI，列表走 `GET /v1/admin/keys`（本机 + admin key）。
- 公网只暴露 `/qwen4/docs`、`/qwen4/health`、`/qwen4/v1/*`；`/qwen4/v1/admin/*` 403，`/qwen4/api/*` 404。
- 自启：`start_services.py` 补 8097/8098；Startup + supervisor 已覆盖；游戏 `rw-server-autostart` 不受影响。
- 实测：models/chat/stream/usage/401/403/429/revoke 全通；qwen4 ~1.5s、dsf ~2–3s；手机 390px 两页无横向溢出。
