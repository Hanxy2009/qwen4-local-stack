# -*- coding: utf-8 -*-
"""agent_check.py - 08:05/10:05 的代理级巡检（仅在有 WARN/FAIL 时唤醒 zcode）

daily_check.py 先做确定性自愈；本脚本读它的 JSON 报告：
  - 无 warnings 且 smoke != FAIL：不启动代理（省 token）
  - 否则启动 headless zcode（--mode yolo），按固定 runbook 复现/修复并写结论
"""
import argparse
import json
import os
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, r"C:\Users\WU\bin")
import boot_calendar as cal  # noqa: E402

BASE = Path(r"C:\Users\WU\bin\qwen4api")
LOGD = Path(r"C:\Users\WU\bin\logs")
WS = Path(r"C:\Users\WU\.zcode\workspace\draft-bd9d7efd-f74a-49e9-bb66-c9098594fb23")
ZCODE = Path(r"C:\Users\WU\bin\zcode.cmd")
PY = r"C:\Program Files\Python312\python.exe"
NO_WIN = 0x08000000


def log(msg):
    LOGD.mkdir(parents=True, exist_ok=True)
    line = f"[{time.strftime('%F %T')}] {msg}"
    with open(LOGD / "agent_check.log", "a", encoding="utf-8") as f:
        f.write(line + "\n")
    print(line)


def wait_report(slot, timeout=1500):
    p = LOGD / f"daily_check_{time.strftime('%Y%m%d')}_{slot}.json"
    end = time.time() + timeout
    while time.time() < end:
        if p.exists() and p.stat().st_mtime > time.time() - 3600:
            return p
        time.sleep(10)
    return p if p.exists() else None


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--slot", required=True)
    a = ap.parse_args()
    if a.slot not in ("0800", "1000"):
        log(f"slot {a.slot}: agent check skipped")
        return 0
    rep = wait_report(a.slot)
    if not rep:
        log(f"slot {a.slot}: report missing after wait; run daily_check fallback")
        subprocess.run([PY, str(BASE / "daily_check.py"), "--slot", a.slot],
                       timeout=1200, creationflags=NO_WIN)
        rep = LOGD / f"daily_check_{time.strftime('%Y%m%d')}_{a.slot}.json"
    try:
        r = json.loads(rep.read_text(encoding="utf-8"))
    except Exception as e:
        log(f"slot {a.slot}: cannot read report {e}; skip")
        return 0
    warn = r.get("warnings") or []
    smoke = r.get("smoke")
    allow, reason, _ = cal.auto_boot_allowed_today()
    expected_off = all(any(k in str(w) for k in (
        "MSI offline", "auto boot skipped", "feed fail", "ssh down",
        "arena markers", "engine metrics")) for w in warn)
    if not allow and expected_off and smoke != "FAIL":
        out = LOGD / f"agent_check_{time.strftime('%Y%m%d')}_{a.slot}.md"
        out.write_text(f"# {a.slot} 巡检\n\n非自动开机日（{reason}），MSI 预期离线；"
                       f"daily_check 已完成 WU 侧检查，未启动代理。\n", encoding="utf-8")
        log(f"slot {a.slot}: non-boot day ({reason}); agent not started")
        return 0
    if not warn and smoke != "FAIL":
        out = LOGD / f"agent_check_{time.strftime('%Y%m%d')}_{a.slot}.md"
        out.write_text(f"# {a.slot} 巡检\n\n无 WARN，smoke={smoke}，未启动代理。\n",
                       encoding="utf-8")
        log(f"slot {a.slot}: clean; agent not started")
        return 0

    prompt = (
        f"你是 {a.slot} 巡检代理。先读报告 {rep} 和 C:\\Users\\WU\\bin\\logs\\daily_check.log 最后 80 行。"
        "daily_check.py 已做基础自愈；现在逐项复现/修复 WARN 与 FAIL："
        "0) 自动开机纪律：只有周一至周五 06:40、周六 07:20 可自动开机；周日与法定节假日"
        "（见 C:\\Users\\WU\\bin\\boot_calendar.json）不得自动开机，除非该日期在 special_boot；"
        "非开机日 MSI 离线属预期，不要调用 msi_heavytask；"
        "1) WU 端口 18805/18806/18807→缺则 python C:\\Users\\WU\\bin\\qwen4api\\start_services.py；"
        "2) MSI 可达/引擎/arena→离线且不在 23:00-06:40 窗口才用 python C:\\Users\\WU\\bin\\msi_heavytask.py --no-autoshutdown \"echo boot\"，引擎 down 用 ssh desktop-direct 触发 schtasks /run /tn StrataServeKeep；"
        "3) 台账/runner→>20min 无 runner 触发 WP_WU_RunnerD_5min；重复 agent 用 msi_agents.py count/kill；"
        "4) P0→引擎在线跑 p0_smoke.py，FAIL 按输出定位。"
        "禁止：重启 MSI/<phone>、23:00-06:40 WOL、杀用户进程、改生产代码、伪造 PASS。"
        f"结论写到 C:\\Users\\WU\\bin\\logs\\agent_check_{a.slot}.md（证据/关键数字/仍存在风险），"
        "并 wkycloud output push 到 local-llm-research；最终答复只输出 5 行以内结论。"
    )
    out_log = LOGD / f"agent_check_{time.strftime('%Y%m%d')}_{a.slot}.log"
    t0 = time.time()
    try:
        with open(out_log, "w", encoding="utf-8") as f:
            subprocess.run([str(ZCODE), "-p", prompt, "--cwd", str(WS),
                            "--mode", "yolo", "--json"],
                           stdout=f, stderr=f, timeout=1500,
                           creationflags=NO_WIN)
        log(f"slot {a.slot}: agent finished in {int(time.time()-t0)}s -> {out_log}")
    except Exception as e:
        log(f"slot {a.slot}: agent failed {type(e).__name__}: {e}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
