# -*- coding: utf-8 -*-
"""hourly_perf.py - 每小时主动巡检：功率/温度/解码/CPU/队列/触发链

只读采集 + 已知安全自愈：
  - serve 掉线 → 触发 MSI StrataServeKeep
  - 引擎在线但无 runner → 触发 WP_WU_RunnerD_5min
  - RunnerD/Supervisor 任务被禁 → 重新启用
告警：温度>80、generating 时功率<80W、tok_s_mean<45、agents>1、台账>25min
输出：C:\\Users\\WU\\bin\\logs\\hourly_perf_YYYYMMDD_HHMM.json + hourly_perf.log
"""
import json
import re
import socket
import subprocess
import time
import urllib.request
from pathlib import Path

BASE = Path(r"C:\Users\WU\.zcode\workspace\draft-bd9d7efd-f74a-49e9-bb66-c9098594fb23\llm_bench_20261206")
LOGD = Path(r"C:\Users\WU\bin\logs")
LEDGER = BASE / "unified_ledger.jsonl"
FEED_KEY = BASE / "feed.key"
STRATA_KEY = Path(r"C:\Users\WU\.config\wky\strata_api.key")
PY = r"C:\Program Files\Python312\python.exe"
NO_WIN = 0x08000000


def log(m):
    LOGD.mkdir(parents=True, exist_ok=True)
    with open(LOGD / "hourly_perf.log", "a", encoding="utf-8") as f:
        f.write(f"[{time.strftime('%F %T')}] {m}\n")


def run(cmd, timeout=60):
    try:
        p = subprocess.Popen(cmd, shell=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                             text=True, encoding="utf-8", errors="replace",
                             creationflags=NO_WIN)
        try:
            out, err = p.communicate(timeout=timeout)
            return p.returncode, (out or "") + (err or "")
        except subprocess.TimeoutExpired:
            subprocess.run(f"taskkill /T /F /PID {p.pid}", shell=True,
                           capture_output=True, creationflags=NO_WIN)
            try:
                out, err = p.communicate(timeout=10)
            except Exception:
                out, err = "", "TIMEOUT"
            return 9, (out or "") + (err or "TIMEOUT")
    except Exception as e:
        return 9, f"{type(e).__name__}: {e}"


def http_json(url, headers=None, timeout=8):
    req = urllib.request.Request(url)
    for k, v in (headers or {}).items():
        req.add_header(k, v)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8", "replace"))


def runner_count():
    rc, out = run(r'powershell -NoProfile -ExecutionPolicy Bypass -File C:\Users\WU\bin\count_runner.ps1', 40)
    try:
        return int((out or "0").strip().splitlines()[-1])
    except Exception:
        return -1


def ledger_age():
    try:
        import datetime
        last = LEDGER.read_text(encoding="utf-8", errors="replace").strip().splitlines()[-1]
        ts = json.loads(last).get("ts", "")
        t = datetime.datetime.strptime(ts, "%Y-%m-%d %H:%M:%S")
        return round((datetime.datetime.now() - t).total_seconds() / 60, 1)
    except Exception:
        return 99999


def main():
    rec = {"ts": time.strftime("%F %T"), "warnings": [], "actions": []}
    # WU services
    rc, out = run([PY, r"C:\Users\WU\bin\qwen4api\start_services.py"], 120)
    rec["wu_services"] = out.strip()[-200:]

    # qwen4api / engine
    try:
        h = http_json("http://127.0.0.1:18805/health", timeout=8)
        rec["engine"] = h
        up = bool(h.get("upstream_up"))
    except Exception as e:
        rec["engine"] = {"error": type(e).__name__}
        up = False
    if up:
        try:
            key = STRATA_KEY.read_text(encoding="utf-8").strip()
            m = http_json("http://<lan-ip>:8085/metrics",
                          {"Authorization": "Bearer " + key}, timeout=8)
            live = m.get("live") or {}
            rec["live"] = {k: live.get(k) for k in
                           ("state", "queued", "tok_s", "tok_s_mean", "prompt_tokens", "generated")}
            rec["requests"] = len(m.get("requests") or [])
            # context guard: production must stay 131072; a leftover experiment context is a WARN
            try:
                mdl = http_json("http://<lan-ip>:8085/v1/models",
                                {"Authorization": "Bearer " + key}, timeout=8)
                ml = None
                for x in (mdl.get("data") or []):
                    ml = x.get("max_model_len") or ml
                rec["max_model_len"] = ml
                if ml and int(ml) != 131072:
                    rec["warnings"].append(f"engine context {ml} != 131072 (production)")
            except Exception:
                pass
            # 请求刚起步时 tok_s_mean 会被前几个 token/prefill 拉低，等 12s 复采一次再判定
            lv = rec["live"]
            if (lv.get("state") == "generating"
                    and isinstance(lv.get("tok_s_mean"), (int, float))
                    and lv["tok_s_mean"] < 45 and (lv.get("generated") or 0) < 40):
                time.sleep(12)
                m = http_json("http://<lan-ip>:8085/metrics",
                              {"Authorization": "Bearer " + key}, timeout=8)
                live = m.get("live") or {}
                rec["live"] = {k: live.get(k) for k in
                               ("state", "queued", "tok_s", "tok_s_mean", "prompt_tokens", "generated")}
                rec["requests"] = len(m.get("requests") or [])
                rec["actions"].append("slow first sample re-probed after 12s")
        except Exception as e:
            rec["live"] = {"error": type(e).__name__}
            rec["warnings"].append("engine metrics fail")
    else:
        rec["actions"].append("serve down -> StrataServeKeep")
        run(r'ssh -o ConnectTimeout=8 desktop-direct "schtasks /run /tn StrataServeKeep"', 40)

    # engine start markers: catch the 12-12 regression class (mmap / --batch / small cache)
    rc, out = run(r'ssh -o ConnectTimeout=8 desktop-direct '
                  r'"C:\PROGRA~1\Python311\python.exe C:\Users\MSI\bin\check_last_start.py"', 60)
    if rc == 0 and out.strip():
        rec["engine_markers"] = out.strip()[-400:]
        mm = re.search(r"experts via mmap -> \[([^\]]*)\]", out)
        if mm and re.search(r"\d", mm.group(1)):
            rec["warnings"].append("engine mmap tier (slow)")
        ms = re.search(r"expert cache .*?-> \['?(\d+)", out)
        if ms:
            slots = int(ms.group(1))
            rec["expert_slots"] = slots
            if slots < 3400:
                rec["warnings"].append(f"expert cache {slots} <3400")
        mb = re.search(r"--batch .*?-> \['?(\d+)", out)
        if mb:
            rec["warnings"].append(f"engine --batch {mb.group(1)} (parallel>1)")
    else:
        rec["warnings"].append("engine marker probe fail")

    # GPU
    rc, out = run(r'ssh -o ConnectTimeout=8 desktop-direct '
                  r'"nvidia-smi --query-gpu=power.draw,temperature.gpu,utilization.gpu,clocks.sm,memory.used --format=csv,noheader"', 40)
    if rc == 0 and out.strip():
        p = [x.strip() for x in out.strip().splitlines()[-1].split(",")]
        try:
            rec["gpu"] = {"power_w": float(p[0].split()[0]), "temp_c": float(p[1]),
                          "util": float(p[2].split()[0]), "sm_mhz": int(p[3].split()[0]),
                          "vram_mib": int(p[4].split()[0])}
        except Exception:
            rec["gpu"] = p
    else:
        rec["gpu"] = {"error": "ssh/nvidia-smi"}
        rec["warnings"].append("gpu probe fail")

    # CPU (MSI total)
    rc, out = run(r'ssh -o ConnectTimeout=8 desktop-direct "wmic cpu get loadpercentage /value"', 40)
    try:
        rec["cpu_pct"] = int([x for x in out.splitlines() if "LoadPercentage" in x][0].split("=")[1])
    except Exception:
        rec["cpu_pct"] = None

    # agents
    rc, out = run(r'ssh -o ConnectTimeout=8 desktop-direct '
                  r'"C:\PROGRA~1\Python311\python.exe I:\AI\files\llm_bench_20261206\msi_agents.py count"', 40)
    try:
        rec["agents"] = int((out or "0").strip().splitlines()[-1])
    except Exception:
        rec["agents"] = -1
    if rec["agents"] > 1:
        rec["warnings"].append(f"agents={rec['agents']} (>1, single-lane expected)")

    # runner/ledger/queue
    nr = runner_count()
    age = ledger_age()
    rec["runner"] = nr
    rec["ledger_age_min"] = age
    # real production queue from the runner log (feed queue can be stale)
    try:
        lines = (BASE / "runner_dual_wu.log").read_text(
            encoding="utf-8", errors="replace").splitlines()[-800:]
        rq = rqn = None
        for ln in lines:
            m = re.search(r"dual batch queue=(\d+)\s+quarantined=(\d+)", ln)
            if m:
                rq, rqn = int(m.group(1)), int(m.group(2))
        rec["runner_queue"] = rq
        rec["runner_quarantined"] = rqn
    except Exception:
        rec["runner_queue"] = None
        rec["runner_quarantined"] = None
    try:
        rec["quarantine_cards"] = json.loads(
            (BASE / "quarantine_cards.json").read_text(encoding="utf-8"))[:10]
    except Exception:
        rec["quarantine_cards"] = []
    if up and nr == 0:
        run(["schtasks", "/run", "/tn", "WP_WU_RunnerD_5min"], 40)
        rec["actions"].append("runner started (none running)")
    if age > 30 and rec.get("agents", 0) == 0:
        rec["warnings"].append(f"ledger stale {age}min (agents=0; runner may be stuck)")
        run(r'powershell -NoProfile -ExecutionPolicy Bypass -File C:\Users\WU\bin\kill_runner.ps1', 60)
        for lk in ("runner_dual.lock", "runner_batch_wu.lock"):
            try:
                (BASE / lk).unlink(missing_ok=True)
            except Exception:
                pass
        run(["schtasks", "/run", "/tn", "WP_WU_RunnerD_5min"], 40)
        rec["actions"].append("stalled runner killed+restarted")
    try:
        fk = FEED_KEY.read_text(encoding="utf-8").strip()
        f = http_json(f"http://<lan-ip>:8097/feed.json?k={fk}", timeout=8)
        rec["queue"] = f.get("queue")
        rec["tps_feed"] = f.get("tps")
    except Exception:
        rec["queue"] = None

    # perf1s last row（本地同步文件名是 YYYY-MM-DD.csv，旧名 perf1s_*.csv 仅作回退）
    try:
        date = time.strftime("%Y-%m-%d")
        p = BASE / "perf_log" / f"{date}.csv"
        if not p.exists():
            p = BASE / "perf_log" / f"perf1s_{time.strftime('%Y%m%d')}.csv"
        rec["perf_last"] = p.read_text(encoding="utf-8", errors="replace").strip().splitlines()[-1]
    except Exception:
        rec["perf_last"] = None

    # task enable states
    for tn in ("WP_WU_RunnerD_5min", "WP_Supervisor_5min"):
        rc, out = run(["schtasks", "/query", "/tn", tn, "/fo", "list"], 30)
        if rc != 0:
            rec["warnings"].append(f"{tn} query fail")
            run(["schtasks", "/change", "/tn", tn, "/enable"], 30)
            rec["actions"].append(f"{tn} re-enabled")

    # thresholds（12-12 起：150W 持续负载下 75-81C 属正常，告警线放到 82C）
    g = rec.get("gpu") or {}
    if isinstance(g, dict):
        if g.get("temp_c", 0) > 82:
            rec["warnings"].append(f"temp {g['temp_c']}C >82")
        if rec.get("live", {}).get("state") == "generating" and g.get("power_w", 999) < 80:
            rec["warnings"].append(f"power {g.get('power_w')}W <80 while generating")
    tm = (rec.get("live") or {}).get("tok_s_mean")
    if isinstance(tm, (int, float)) and tm < 45:
        rec["warnings"].append(f"tok_s_mean {tm} <45")

    out = LOGD / f"hourly_perf_{time.strftime('%Y%m%d_%H%M')}.json"
    out.write_text(json.dumps(rec, ensure_ascii=False, indent=1), encoding="utf-8")
    log(f"ok up={up} agents={rec.get('agents')} runner={nr} age={age} "
        f"gpu={rec.get('gpu')} cpu={rec.get('cpu_pct')} warn={len(rec['warnings'])}")
    for w in rec["warnings"]:
        log("WARN " + w)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
