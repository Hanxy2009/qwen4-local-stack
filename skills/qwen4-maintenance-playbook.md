---
name: qwen4-maintenance-playbook
description: Qwen4 维护管理员（DSF）的 7 天分析→灵活决策→安全执行→案例积累流程。用于每小时维护、高温降频、stale job/P1、上游 keeper、管理台维护记录与经验复盘。触发：Qwen4 维护、7天分析、热保护、job 卡死、维护记录。
---

# Qwen4 维护管理员 Playbook

## 原则

- **先分析后动作**：每次维护默认读取最近 7 天趋势 + 当前状态，DSF 先给诊断和决策，再从候选动作中选择；不机械套固定阈值。
- **按现状灵活调整**：正常就 `observe`；高温降频才 `thermal_guard_on`；恢复才 `thermal_guard_off`；只有候选里存在的 job/P1 才能停/标失败。
- **安全边界**：不改 parallel/ram-experts/context、不重启 MSI/<phone>、不杀用户进程、不伪造指标。
- **每次留痕**：维护报告写 DB；每次追加 `maintenance_cases.jsonl`；`skills_used` 一并记录。

## 数据源（7 天窗口）

- `C:\Users\WU\bin\logs\hourly_perf_*.json`：功率/温度/SM/利用率/decode；统计均值、峰值、降频样本、高温样本。
- `qwen_admin.sqlite3` 的 `maintenance_reports`：历史报告、actions、skills。
- P1 `p1_orchestrator.sqlite3`：status 分布、失败模式、`running/verifying >45min` 卡死。
- `qwen4api/qwen_jobs/*.json`：job 成功/失败/超时、耗时。
- 当前：`/system/status`、latest_perf、queue、thermal_guard。

## 决策与执行

DSF 输出 Markdown + 末尾 JSON：

```json
{"actions":[{"id":"observe","reason":"..."}],"skills":["qwen4api-gateway","qwen4-maintenance-playbook"],"reason":"..."}
```

动作白名单（必须来自 `candidates`）：

| type | 作用 | 安全条件 |
|---|---|---|
| `observe` | 只记录 | 默认 |
| `thermal_guard_on` | 写 `qwen_thermal_guard.json`，20min 阻止 `job_start` | temp≥78 且 0<SM<2000 |
| `thermal_guard_off` | 解除保护 | 温度/SM 已恢复且 DSF 判断 |
| `stop_job` | `job_stop(target)` | job 运行超过 timeout+300s |
| `mark_stale_p1` | P1 `running/verifying` 标 failed | >45min |
| `strata_keeper` | 触发 MSI `StrataServeKeep` | upstream down |

执行结果分 `planned` / `applied`，写入报告；DSF 不可用时只记录、不自动执行非关键动作。

## 记录

- 报告表新增字段：`analysis_json`（7天历史+候选+决策）、`skills_json`、`planned_json`、`applied_json`。
- 每次运行追加：`C:\Users\WU\bin\qwen4api\maintenance_cases.jsonl`，一行一个 case：ts/report_id/title/skills/decisions/planned/applied/dsf_excerpt。
- 复盘时先看最近 20 行 case，找重复症状（高温、stale job、P1 卡死、runner 积压）再改 skill/阈值。

## 已知案例

- **高温降频**：79.5°C / 1980MHz → guard ON；75°C / 2050MHz 连续两次 → OFF。软件层只阻止新长 job，不调风扇/功耗墙。
- **stale job**：P1 重启后 job 状态文件可能残留；`job_stop` 从状态文件恢复 PID 并 taskkill。
- **P1 卡死**：>45min 的 running/verifying 标 failed，避免永久占位；重试时拆成更小子任务。
- **管理台慢/点不开**：DSF 输出用 `/api/dsf_cards` 索引 + `/api/dsf_detail/{id}`；维护用 compact；前端 8s/5min 缓存。
- **聊天没反应**：简单队列/功率/温度/job 走本地快照快答；复杂问题 typing + 90s 超时。

## 运行

```bat
python C:\Users\WU\bin\qwen4api\qwen_hourly_ops.py          :: 7天分析+按DSF决策执行
python C:\Users\WU\bin\qwen4api\qwen_hourly_ops.py --no-fix :: 只分析不执行
```

管理台：`https://wu-<pi-node>.<tailnet>.ts.net:10001/` → 维护；报告可点开看 skills/planned/applied。

## 坑

- DSF JSON 必须用完整 fenced block；解析器只认 `{"actions":[...]}`，不接受裸数组。
- `thermal_guard_on` 必须带真实 temp/SM，不要用假值写 guard。
- `mark_stale_p1` 只能改 DB 状态，不能杀仍在跑的 P1 线程；重启 P1 前先确认无活跃。
- `recent_failed` 只看近 1h，历史失败不要每小时重复报警。
- `/api/jobs` 只绑 tailnet/127.0.0.1，不公网暴露。
