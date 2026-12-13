# -*- coding: utf-8 -*-
"""daily_check.py - 每日 06:45/08:00/10:00 进度检查与自愈（WU 侧）

检查：
  1) WU 服务 18805/18806/18807（缺则 start_services.py 补）
  2) supervisor 自检（非 06:45 直接跑，06:45 只记录）
  3) MSI 可达性；08:00/10:00 若不在禁开窗口且 MSI 离线，走 msi_heavytask 闸门开机
  4) Strata /health + arena 模式（ssh 读引擎日志最后标记）
  5) 生产台账新鲜度 / runner 是否存在；空闲 >20min 且服务正常则触发 RunnerD
  6) P0 frontdoor /health；08:00/10:00 若引擎在线跑 p0_smoke.py
  7) 写 JSON 报告 + 追加 daily_check.log

纪律：不重启 MSI；23:00-06:40 不 WOL；不杀用户进程；只做已知安全修复。
"""
import argparse
import json
import socket
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

sys.path.insert(0, r"C:\Users\WU\bin")
import boot_calendar as cal  # noqa: E402

BASE = Path(r"C:\Users\WU\bin\qwen4api")
LOGD = Path(r"C:\Users\WU\bin\logs")
LEDGER = Path(r"C:\Users\WU\.zcode\workspace\draft-bd9d7efd-f74a-49e9-bb66-c9098594fb23\llm_bench_20261206\unified_ledger.jsonl")
FEED_KEY = Path(r"C:\Users\WU\.zcode\workspace\draft-bd9d7efd-f74a-49e9-bb66-c9098594fb23\llm_bench_20261206\feed.key")
STRATA_KEY = Path(r"C:\Users\WU\.config\wky\strata_api.key")
PY = r"C:\Program Files\Python312\python.exe"
MSI_IP = "<lan-ip>"
NO_WIN = 0x08000000


def log(msg):
    LOGD.mkdir(parents=True, exist_ok=True)
    line = f"[{time.strftime('%F %T')}] {msg}"
    with open(LOGD / "daily_check.log", "a", encoding="utf-8") as f:
        f.write(line + "\n")
    print(line)


def run(cmd, timeout=120, shell=False):
    try:
        r = subprocess.run(cmd, shell=shell, capture_output=True, text=True,
                           encoding="utf-8", errors="replace",
                           creationflags=NO_WIN, timeout=timeout)
        return r.returncode, (r.stdout or "") + (r.stderr or "")
    except Exception as e:
        return 9, f"{type(e).__name__}: {e}"


def port_open(port, timeout=1.5):
    s = socket.socket()
    s.settimeout(timeout)
    try:
        s.connect(("127.0.0.1", port))
        return True
    except OSError:
        return False
    finally:
        try:
            s.close()
        except Exception:
            pass


def http_json(url, headers=None, timeout=15, data=None):
    req = urllib.request.Request(url, data=data, method="POST" if data else "GET")
    for k, v in (headers or {}).items():
        req.add_header(k, v)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8", "replace"))


def boot_window_ok():
    t = time.localtime()
    cur = t.tm_hour * 60 + t.tm_min
    return not (cur >= 23 * 60 or cur < 6 * 60 + 40)


def ssh_ok(timeout=12):
    rc, out = run(r'ssh -o ConnectTimeout=8 -o BatchMode=yes desktop-direct "echo UP"',
                  timeout=timeout, shell=True)
    return rc == 0 and "UP" in out


def ledger_age_min():
    try:
        last = LEDGER.read_text(encoding="utf-8", errors="replace").strip().splitlines()[-1]
        ts = json.loads(last).get("ts", "")
        import datetime
        t = datetime.datetime.strptime(ts, "%Y-%m-%d %H:%M:%S")
        return round((datetime.datetime.now() - t).total_seconds() / 60, 1)
    except Exception:
        return 99999


def runner_count():
    ps = ('@(Get-CimInstance Win32_Process -Filter "Name=\'python.exe\'" | '
          'Where-Object {$_.CommandLine -match \'runner_dual|runner_batch\'}).Count')
    rc, out = run(["powershell", "-NoProfile", "-Command", ps], timeout=40)
    try:
        return int((out or "0").strip().splitlines()[-1])
    except Exception:
        return -1


def ensure_wu_services(actions):
    rc, out = run([PY, str(BASE / "start_services.py")], timeout=120)
    actions.append("start_services: " + (out or "").strip()[-160:])
    return {"18805": port_open(18805), "18806": port_open(18806), "18807": port_open(18807)}


def ensure_msi(slot, actions, warnings):
    ping = run(["ping", "-n", "2", "-w", "1000", MSI_IP], timeout=12)[0] == 0
    if not ping and slot in ("0800", "1000") and boot_window_ok():
        allow, reason, expected = cal.auto_boot_allowed_today()
        if not allow:
            warnings.append(f"MSI offline; auto boot skipped ({reason})")
            log(f"autoboot skipped: {reason}")
        else:
            log("MSI offline -> msi_heavytask gate (no-autoshutdown)")
            rc, out = run([PY, r"C:\Users\WU\bin\msi_heavytask.py",
                           "--no-autoshutdown", "echo boot"], timeout=420)
            actions.append("msi_heavytask boot: " + (out or "").strip()[-200:])
            for _ in range(36):
                if ssh_ok(8):
                    break
                time.sleep(5)
    elif not ping:
        warnings.append("MSI offline; boot not attempted (slot/window)")
    if ping or ssh_ok(8):
        # engine down but MSI up -> let keeper do the arena-safe start
        try:
            h = http_json("http://127.0.0.1:18805/health", timeout=8)
            up = bool(h.get("upstream_up"))
        except Exception:
            up = False
        if not up:
            rc, out = run(r'ssh -o ConnectTimeout=8 desktop-direct "schtasks /run /tn StrataServeKeep"',
                          timeout=40, shell=True)
            actions.append("trigger StrataServeKeep: rc=%s" % rc)
    return ping


def engine_status(warnings):
    try:
        h = http_json("http://127.0.0.1:18805/health", timeout=10)
        up = bool(h.get("upstream_up"))
    except Exception as e:
        h, up = {"error": type(e).__name__}, False
    info = {"qwen4api": h, "up": up}
    if up:
        try:
            key = STRATA_KEY.read_text(encoding="utf-8").strip()
            m = http_json(f"http://{MSI_IP}:8085/metrics",
                          headers={"Authorization": "Bearer " + key}, timeout=10)
            live = m.get("live") or {}
            info["live"] = {k: live.get(k) for k in ("state", "queued", "tok_s", "tok_s_mean")}
        except Exception as e:
            warnings.append("engine metrics fail: " + type(e).__name__)
    return info


def arena_mode(warnings):
    if not ssh_ok(8):
        warnings.append("ssh down; arena mode unknown")
        return "unknown"
    rc, out = run(r'ssh -o ConnectTimeout=8 desktop-direct "findstr /c:\"arena: locked\" '
                  r'/c:\"experts via mmap\" C:\Users\MSI\AppData\Local\Strata\launch\qwen4.engine.log"',
                  timeout=30, shell=True)
    lines = [x for x in (out or "").splitlines() if x.strip()]
    if not lines:
        warnings.append("arena markers not found")
        return "unknown"
    last = lines[-1]
    return "arena" if "arena: locked" in last else ("mmap" if "experts via mmap" in last else "unknown")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--slot", default=time.strftime("%H%M"))
    ap.add_argument("--no-smoke", action="store_true")
    a = ap.parse_args()
    actions, warnings = [], []
    report = {"ts": time.strftime("%F %T"), "slot": a.slot}

    wu = ensure_wu_services(actions)
    report["wu"] = wu
    if not all(wu.values()):
        warnings.append("WU service missing: " + str(wu))

    if a.slot != "0645":
        rc, out = run([PY, r"C:\Users\WU\.zcode\workspace\draft-bd9d7efd-f74a-49e9-bb66-c9098594fb23"
                       r"\llm_bench_20261206\wu_supervisor.py"], timeout=180)
        actions.append("supervisor rc=%s %s" % (rc, (out or "").strip()[-120:]))
    else:
        actions.append("supervisor skipped at 0645")

    msi_up = ensure_msi(a.slot, actions, warnings)
    report["msi_ping"] = msi_up
    engine = engine_status(warnings)
    report["engine"] = engine
    report["arena"] = arena_mode(warnings) if engine.get("up") else "engine_down"

    age = ledger_age_min()
    nr = runner_count()
    report["ledger_age_min"] = age
    report["runner"] = nr
    if engine.get("up") and age > 20 and nr == 0:
        rc, out = run(["schtasks", "/run", "/tn", "WP_WU_RunnerD_5min"], timeout=40)
        actions.append("runner started (idle>20min) rc=%s" % rc)
    elif engine.get("up") and age > 60:
        warnings.append(f"ledger stale {age}min (runner={nr})")

    # feed / queue (best effort)
    try:
        fk = FEED_KEY.read_text(encoding="utf-8").strip()
        f = http_json(f"http://{MSI_IP}:8097/feed.json?k={fk}", timeout=8)
        report["queue"] = f.get("queue")
        report["tps"] = f.get("tps")
    except Exception as e:
        report["queue"] = None
        warnings.append("feed fail: " + type(e).__name__)

    # frontdoor health
    try:
        report["frontdoor"] = http_json("http://127.0.0.1:18807/health", timeout=8)
    except Exception as e:
        report["frontdoor"] = {"error": type(e).__name__}
        warnings.append("frontdoor down")

    # P0 smoke at 08:00/10:00 if engine up
    if a.slot in ("0800", "1000") and not a.no_smoke and engine.get("up"):
        rc, out = run([PY, str(BASE / "p0_smoke.py"), "--no-qwen"], timeout=300)
        ok = "RESULT PASS" in (out or "")
        report["smoke"] = "PASS" if ok else "FAIL"
        if not ok:
            warnings.append("p0_smoke FAIL")
        actions.append("p0_smoke rc=%s" % rc)
    else:
        report["smoke"] = "SKIP"

    report["actions"] = actions
    report["warnings"] = warnings
    out = LOGD / f"daily_check_{time.strftime('%Y%m%d')}_{a.slot}.json"
    out.write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")
    log(f"slot={a.slot} msi={msi_up} engine={engine.get('up')} arena={report['arena']} "
        f"age={age} runner={nr} smoke={report.get('smoke')} warn={len(warnings)}")
    for w in warnings:
        log("WARN " + w)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
