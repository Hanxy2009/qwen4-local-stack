# 悬浮窗（Monitor v4/v5）

Tkinter 桌面悬浮窗：简洁/全面双模式、右上角模式切换、几何记忆、Qwen4 摘要卡、token 成本统计 footer。

- **设计文档** → [`skills/qwen4-monitor-ui.md`](../skills/qwen4-monitor-ui.md)（字段 schema、模块划分、样式决策、坑表都在里面）
- **源码**：`msi_monitor_v4.py` / `mon_ai.py` / `mon_settings.py` / `mon_hidden_launch.py`，运行在推理工作站 `I:\AI\tools\monitor\`，将在下次同步时补入本目录

v5（全面版）增加：双车道状态、30s/10m/5h 性能曲线、DeepSeek-Flash 精确成本明细、任务卡抽屉。
v4（简洁版）保留为 fallback。
