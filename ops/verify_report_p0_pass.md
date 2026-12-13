# P0 Frontdoor 验收报告（第 3 轮，P0-6 复验）
nonce: b1250ce675b04f45
verdict: PASS

P0-6 文档: PASS
- README:27 已改为 admin key 仅用于 `/v1/admin/keys` 的 X-Admin-Key、不用于推理，与代码一致（frontdoor.py:604-618：取 x-admin-key，仅用于该端点）。
- README:79 声称“仅本机 127.0.0.1/::1 + 常量时间比较 + 无/错/非本机 403”，与代码逐项一致：frontdoor.py:610 本机来源校验、613 `hmac.compare_digest`、615 同一 OAIError 403；返回 `data` 明确剔除 sha（frontdoor.py:617）。实测：本机带 key 200（40 条，字段无 sha、无 q4o-）、无 key 403、经主机 LAN IP <ts-ip> 访问 403；日志未出现 admin key/X-Admin-Key。
- README:98 与笔记:36 已改为“admin 写操作仍走 CLI，已做本机只读 GET /v1/admin/keys”，与实际代码/端点一致；README:60 的 429 均带 Retry-After 与代码 208/214/221 一致；笔记:51“30 项断言”与 p0_smoke 成功路径 30 项一致（31 处 check 含 1 处异常兜底）。P0-6 原矛盾消除。
- 新增 fallback 失败响应 `X-Fallback` 头（frontdoor.py:309-310、593）属代码行为，文档未承诺该头，不构成不一致；建议补一行文档（P1）。

P0-1..P0-5 结论不变: PASS
- 新代码仅改 admin 鉴权与 fallback 头；P0-1 Retry-After 计算仍在（frontdoor.py:208/214/221），P0-3 锁内检查+预扣仍在（196、228），P0-4 sha 存储与剔除仍在（271、617、632）；p0_smoke 未改动（mtime 23:48:59，30 项）。
- P0-5：服务已重启加载新代码（PID 19852，启动 23:59:17，晚于 frontdoor.py mtime 23:58:53），/health 200，start_services --check 三端口 True；此前 smoke 的 key 创建/撤销、config 无残留证据仍有效。
- P0-2 环境限制未消除：MSI 仍掉线（frontdoor /health 报 qwen4 `ReadTimeout`），Qwen4/fallback 200 不可复跑；按 23:50-23:51 日志（fallback 事件 rid 对应 qwen4 POST 200）与未改动的 adapter 代码判定不回归。

P1:
- README 补记 503/504 回退失败响应新增 `X-Fallback: qwen4`。
- p0_smoke 在 MSI 掉线时仍输出 RESULT FAIL，建议增加环境预检/UNKNOWN 标记，避免误判代码回归。
- admin 端点应用层已限本机，但监听仍为 0.0.0.0；可作为纵深防御后续处理。

未验证项: 当前 MSI 掉线，Qwen4 路由与 fallback 200 无法现环境复跑（依据历史日志）；冷启动 kill/restart 未由验收员重复执行（PID/启动时间/日志证据一致）。
