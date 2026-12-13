# -*- coding: utf-8 -*-
"""hourly_agent.py - 每小时代理级巡检：仅当 hourly_perf 报告有 WARN 时唤醒 zcode

无 WARN 不烧 token。触发时按 runbook 分析 power/temp/CPU/decode/queue/触发链并修复。
"""
import glob
import json
import subprocess
import sys
import time
from pathlib import Path

LOGD = Path(r"C:\Users\WU\bin\logs")
WS = Path(r"C:\Users\WU\.zcode\workspace\draft-bd9d7efd-f74a-49e9-bb66-c9098594fb23")
ZCODE = Path(r"C:\Users\WU\bin\zcode.cmd")
PY = r"C:\Program Files\Python312\python.exe"
NO_WIN = 0x08000000


def log(m):
    LOGD.mkdir(parents=True, exist_ok=True)
    with open(LOGD / "hourly_agent.log", "a", encoding="utf-8") as f:
        f.write(f"[{time.strftime('%F %T')}] {m}\n")


def latest_report():
    files = sorted(glob.glob(str(LOGD / "hourly_perf_*.json")))
    if not files:
        return None
    p = Path(files[-1])
    if time.time() - p.stat().st_mtime > 1800:
        return None
    return p


def main():
    rep = latest_report()
    if rep is None:
        log("no fresh hourly_perf report; skip")
        return 0
    try:
        r = json.loads(rep.read_text(encoding="utf-8"))
    except Exception as e:
        log(f"report unreadable: {e}")
        return 0
    warn = r.get("warnings") or []
    if not warn:
        log(f"clean ({rep.name}); agent not started")
        return 0
    prompt = (
        f"你是每小时性能巡检代理。读 {rep} 和 C:\\Users\\WU\\bin\\logs\\hourly_perf.log 最后 80 行。"
        "分析 power/temp/util/tok_s_mean/CPU/queue/agents/runner/触发链；对已知问题按 runbook 修复："
        "serve down→ssh 触发 StrataServeKeep；无 runner→/run WP_WU_RunnerD_5min；"
        "重复 agent→msi_agents.py count/kill；服务缺失→start_services.py。"
        "禁止：重启 MSI/<phone>、23:00-06:40 WOL、杀用户进程、改生产代码、伪造指标。"
        f"结论写 C:\\Users\\WU\\bin\\logs\\hourly_agent_{time.strftime('%Y%m%d_%H%M')}.md，"
        "并 wkycloud output push 到 local-llm-research；最终只输出 5 行以内。"
    )
    out = LOGD / f"hourly_agent_{time.strftime('%Y%m%d_%H%M')}.log"
    t0 = time.time()
    try:
        with open(out, "w", encoding="utf-8") as f:
            subprocess.run([str(ZCODE), "-p", prompt, "--cwd", str(WS),
                            "--mode", "yolo", "--json"],
                           stdout=f, stderr=f, timeout=1200,
                           creationflags=NO_WIN)
        log(f"agent finished {int(time.time()-t0)}s -> {out}")
    except Exception as e:
        log(f"agent failed {type(e).__name__}: {e}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
