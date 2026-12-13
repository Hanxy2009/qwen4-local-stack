# -*- coding: utf-8 -*-
"""qwen4_route.py — 本地 Qwen4 任务分流器（command / reasoning / cloud）

用途：主代理在派发本地 Qwen 前跑一次，按“任务类型 + 调用强度 + 队列状态”选轨：
  fast  -> qwen4-runner（低思考、Bash/Read/Glob/Grep）
  deep  -> qwen4-local（7 工具、medium）
  cloud -> DSF/云端（Qwen 忙、长上下文、视觉、联网、高风险）

不修改引擎参数；只读 /health，不写凭据。
"""
from __future__ import annotations

import argparse
import json
import re
import sys

import httpx

QWEN_HEALTH = "http://127.0.0.1:18805/health"

COMMAND_RE = re.compile(
    r"(运行|执行|跑一下|跑一条|命令|终端|shell|bash|cmd|powershell|"
    r"git\s|npm\s|pnpm\s|pytest|python\s|node\s|tsc\s|ls\s|cat\s|"
    r"grep\s|find\s|stat\s|tail\s|head\s|curl\s|wmic\s|tasklist)",
    re.I,
)
REASON_RE = re.compile(
    r"(为什么|分析|设计|架构|权衡|方案|推理|证明|比较|评价|写作|改写|总结|"
    r"规划|拆解|取舍|评审|裁决|debug|根因|优化建议)",
    re.I,
)
VISION_RE = re.compile(r"(图片|截图|视觉|看图|image|screenshot|ocr|视频帧)", re.I)
NET_RE = re.compile(r"(联网|搜索|网页|http[s]?://|url|fetch|下载|爬取)", re.I)
HIGH_RE = re.compile(r"(验收|终审|审计|安全|生产|发布|删除|迁移|不可逆|密钥)", re.I)


def qwen_health(timeout=2.0) -> dict:
    try:
        r = httpx.get(QWEN_HEALTH, timeout=timeout)
        if r.status_code == 200:
            return r.json()
    except Exception:
        pass
    return {}


def route(prompt: str, chars: int = 0, vision: bool = False,
          intensity: str = "normal", force: str = "") -> dict:
    text = prompt or ""
    chars = int(chars or len(text))
    health = qwen_health()
    up = bool(health.get("upstream_up"))
    busy = bool(health.get("queue_busy"))
    reason = []
    if force in ("fast", "deep", "cloud"):
        return {"lane": force, "agent": {"fast": "qwen4-runner",
                                         "deep": "qwen4-local",
                                         "cloud": None}[force],
                "model": "dsf" if force == "cloud" else "qwen4",
                "reason": "forced", "health": health}
    if vision or VISION_RE.search(text):
        reason.append("vision")
        lane = "cloud"
    elif chars > 16000:
        reason.append("context>16k")
        lane = "cloud"
    elif NET_RE.search(text):
        reason.append("needs-network")
        lane = "cloud"
    elif HIGH_RE.search(text):
        reason.append("high-stakes")
        lane = "cloud"
    elif not up:
        reason.append("qwen-down")
        lane = "cloud"
    elif busy:
        reason.append("qwen-queue-busy")
        # 交互/短任务直接上云，避免排在生产任务后面；后台可继续排队
        lane = "cloud" if intensity != "background" else "deep"
    elif intensity == "high":
        reason.append("call-intensity-high")
        lane = "cloud"
    elif COMMAND_RE.search(text) and not REASON_RE.search(text) and chars < 1500:
        reason.append("command-like")
        lane = "fast"
    else:
        reason.append("reasoning/content")
        lane = "deep"
    return {
        "lane": lane,
        "agent": {"fast": "qwen4-runner", "deep": "qwen4-local", "cloud": None}[lane],
        "model": "dsf" if lane == "cloud" else "qwen4",
        "reason": ",".join(reason),
        "health": {"upstream_up": up, "queue_busy": busy,
                   "queue_depth": health.get("queued_now"),
                   "requests": health.get("requests")},
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--prompt", required=True)
    ap.add_argument("--chars", type=int, default=0)
    ap.add_argument("--vision", action="store_true")
    ap.add_argument("--intensity", choices=["low", "normal", "high", "background"],
                    default="normal")
    ap.add_argument("--force", choices=["fast", "deep", "cloud"], default="")
    a = ap.parse_args()
    print(json.dumps(route(a.prompt, a.chars, a.vision, a.intensity, a.force),
                     ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
