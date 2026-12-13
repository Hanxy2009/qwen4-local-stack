---
name: msi-task-scheduling
description: MSI 无人值守任务队列调度纪律与实战坑表（2026-12-07/08 两日 250+卡实测）：短批断点/发车验首卡/触发跳过/时钟校准/实例卫生/两日量排程。涉及"MSI 派任务/排队列/无人值守跑批/检查点"时加载。
---

# MSI 无人值守任务调度（两日 250+ 卡实测定版）

## 一、架构定式（唯一可靠形态）

```
WU 会话内编排器（人/智能监督）──每 30min schtasks──▶ 短命批 runner（≤6卡即退+断点）
        │                                              │
        └─ 每小时探针（功率/硬件/队列差分/产物/每卡时间轴）◀── ledger 断点续跑
```

- **禁长驻编排器**：WMI/ssh 起的长驻 python 在无人值守期反复死亡（两日 3 次实证）；一切编排用「schtasks 短命批 + ledger 断点」。
- **禁把开机/WOL 类操作放计划任务**：schtasks 交互会话里跑 ssh/WOL 子进程会卡死（08 晨实证 26 分钟无日志）；开机走闸门工具人工/会话触发。
- **禁 MSI 侧 schtasks 触发自己的交互链**：静默拒绝率实测 ~50%；能 WU 编排就 WU 编排。

## 二、发车与验证（缺一即事故）

1. **发车必验首卡**：启动后等第一张卡入账（tok_c>0 或产物落盘）才算发车成功；首卡失败立即修，不带病跑批（08 晨 agent_loop NameError 全天秒死即此教训）。
2. **实例卫生**：发新实例前清全部旧实例，匹配名要覆盖**所有历史命名变体**（runner_v3/b2_runner/runner_local/agent_loop/distill…），清后复核 Count=0。
3. **patch 三验**：改 agent_loop/runner 必须 ①WU AST ②MSI AST ③前台单卡实跑，才可上队列。heredoc patch 高危（`\U` `\f` 转义连环坑），一律 Read+Edit。
4. **单任务铁律**：同一时间一个 GPU 任务；并发实例互踩会导致 ledger 互写与 GPU 争用。

## 三、触发与空窗

- **触发会跳**：schtasks 分钟级任务的上一点若任务仍在运行则静默跳过 → 45min 间隔+30min 批 = 15min 空窗累积；**20min 间隔触发**（批 30min 也不空），busy 检查防重入。
- **空载判定**：PROCS=0 且 ledger 零增量 >10min = 空载 → 手动 /run 补发。
- **06:40 开机**：闸门工具触发；开机后 enable 短批任务 + /run 首批。

## 四、监测与时间轴（每小时）

- 探针采集：GPU 功率均值（12 点采样）+ RAM/CPU/VRAM + ledger 差分（本小时卡数/tok）+ 产物计数（modules/skills/组装件）。
- **每卡时间轴**：ledger 全量重建 TIMELINE.jsonl/md（每卡轮次/时刻/ok/tok/GPU 秒）——检查点随报告推云。
- 检查点：12:00（用户过目）与 22:55（收口前）自动汇总+推玩客云。
- **时钟**：Git Bash `date` 受 MSYS 时区显示偏差（-7h），**读时间一律 PowerShell Get-Date**；双机 NTP 校准验证（-0.05s）。

## 五、两日量排程法

1. 队列按优先级分层：P0 修复轮 → P1 核心批次 → P2 海量蒸馏 → P3 附属实验。
2. 实测速度定档：聚焦蒸馏卡 2-5min（轻 skill）/8-15min（重 skill）；结构化卡 2-4min；深度开发卡 5-15min。两天 ≈ 400-500 卡。
3. **中途不留空挡**：短批触发密 + 断点续跑 + 失败卡自动入账不阻塞 → 唯一空载源是触发跳过，加密触发即消。
4. 检查点前 30 分钟停止派长卡（防截断浪费）；失败卡自动入账，二轮聚焦重跑。

## 六、坑表（实测必录）

- `taskkill /IM python.exe` 连 serve 一起杀（引擎也是 python.exe）——按 PID 或专用 kill 脚本。
- keys.json 只存 sha：明文 key 仅 key add 一次，自测走 .selftest_key 文件。
- schtasks /change /tr 要密码 → /delete + /create。
- PowerShell 内联 `$_` 过 Git Bash 必须转义（或写 .ps1 scp 执行）。
- 多模态测试图 ≥300×300（1×1 上游 400）。
- 断点续跑的 ledger 是唯一真相源：ok=True 跳过，False/缺失重跑。

## 12-09 晨补录：计划任务双重失效（必录）

1. **`/sc once` 一次性任务不会自动复发**：WP_Daily_0640 昨天 06:40 用掉后今天根本没触发，MSI 全程离线 3 小时（06:40→09:40 才被手动发现）。**每日开机类任务必须 `/sc daily`**（今天已建 WP_Daily_0640R，daily 06:40）。
2. **`schtasks /change /tr` 在部分参数组合下直接报用法错误**（不带 /ru 时）；改命令一律 `/delete + /create`（昨日已录，今日复现）。
3. **开机后 40 秒内 schtasks 服务未就绪**，建保活任务可能失败 → 开机脚本里 sleep≥40s 再建；或建完立刻 `/run` 并二次校验。
4. **验证闭环**：每天开机 10 分钟内必须验「serve UP + GPU 功率>100W + ledger 有新行」三件套，缺一即修（watch_hourly 已实现 15 分钟周期自动修）。
