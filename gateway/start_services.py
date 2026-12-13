# -*- coding: utf-8 -*-
"""start_services.py — WU 侧 qwen4api(:18805) + qwen4tasks(:18806) + frontdoor(:18807)
                    + keypage(:8096) + public portal(:8097) 静默自启/自愈

为什么需要：WU 每日 09:00 重启会收割这两个常驻服务；09:20 的编排日检因此
ConnectionRefused。supervisor 每 5 分钟探活，缺哪个补哪个；另有登录任务立即拉起。

用法：
  python start_services.py          # 缺哪个起哪个（幂等）
  python start_services.py --check  # 只报告端口状态，不起服务
"""
import socket
import subprocess
import sys
import time
from pathlib import Path

BASE = Path(r"<home>\bin\qwen4api")
P1_DIR = Path(r"<home>\.zcode\workspace\draft-bd9d7efd-f74a-49e9-bb66-c9098594fb23\llm_bench_20261206")
PY = r"C:\Program Files\Python312\python.exe"
NO_WIN = 0x08000000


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


def spawn(script, port, logname):
    log = open(BASE / logname, "a", encoding="utf-8", errors="replace")
    subprocess.Popen(
        [PY, str(BASE / script), "serve", "--port", str(port)],
        cwd=str(BASE), stdout=log, stderr=log, creationflags=NO_WIN,
        close_fds=True)


def main():
    check_only = "--check" in sys.argv
    status = {"18805": port_open(18805), "18806": port_open(18806),
              "18807": port_open(18807), "8098": port_open(8098),
              "8097": port_open(8097), "18808": port_open(18808)}
    if check_only:
        print(status)
        return 0
    if not status["18805"]:
        spawn("qwen4api.py", 18805, "serve_18805.log")
        print("started 18805")
    if not status["18806"]:
        spawn("qwen4tasks.py", 18806, "tasks_18806.log")
        print("started 18806")
    if not status["18807"]:
        spawn("frontdoor.py", 18807, "frontdoor_stdout.log")
        print("started 18807")
    if not status["8098"]:
        spawn("keypage.py", 8098, "keypage_8098.log")
        print("started 8098")
    if not status["8097"]:
        spawn("portal.py", 8097, "portal_8097.log")
        print("started 8097")
    if not status["18808"] and (P1_DIR / "p1_orchestrator.py").exists():
        log = open(BASE / "p1_18808.log", "a", encoding="utf-8", errors="replace")
        subprocess.Popen(
            [PY, str(P1_DIR / "p1_orchestrator.py"), "serve", "--port", "18808"],
            cwd=str(P1_DIR), stdout=log, stderr=log, creationflags=NO_WIN,
            close_fds=True)
        print("started 18808")
    time.sleep(2)
    print({k: port_open(int(k)) for k in status})
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
