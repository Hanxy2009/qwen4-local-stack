# -*- coding: utf-8 -*-
"""runner_boot_wait.py - WU 登录时立即拉起常驻双车道（不等 5 分钟节拍）

- 非自动开机日（周日/法定节假日，且无 special_boot）：不启动，避免空转
- 其余日期：直接触发 WP_WU_RunnerD_5min；loop runner 自己会等 MSI serve 就绪
"""
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, r"<home>\bin")
import boot_calendar as cal  # noqa: E402

LOG = Path(r"<home>\bin\logs\runner_boot.log")
NO_WIN = 0x08000000


def log(m):
    LOG.parent.mkdir(parents=True, exist_ok=True)
    with open(LOG, "a", encoding="utf-8") as f:
        f.write(f"[{time.strftime('%F %T')}] {m}\n")


def main():
    allow, reason, expected = cal.auto_boot_allowed_today()
    if not allow:
        log(f"skip runner boot: {reason}")
        return 0
    subprocess.run(["schtasks", "/run", "/tn", "WP_WU_RunnerD_5min"],
                   capture_output=True, timeout=60, creationflags=NO_WIN)
    log(f"triggered WP_WU_RunnerD_5min ({reason}, expected {expected})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
