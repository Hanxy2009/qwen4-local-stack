#!/usr/bin/env python3
# -*- coding: utf-8 -*-
r"""qwen4api -- WU 侧本地 Qwen4 统一 API 网关（MSI Strata 后端）

定位：把 MSI 上的 Strata Qwen4-35B-A3B(:8085) 包装成本机常驻 OpenAI 兼容服务，
统一「本地部署 vs 云端套餐」token 度量衡，补齐云端看不到的运维参数：
  - API Key 协议（多 key / 限额 / 三桶记账 / 撤销），与订阅制 sk- 密钥同构
  - GET  /v1/models        上下文容量、档位表、模态、思考强度、计费模型
  - GET  /system/status    上下文结构、RAM/VRAM、MSI 电源忙闲、引擎实时账本
  - POST /v1/chat/completions  文字+图片、自动上下文压缩、计费当量、流式
  - GET  /v1/usage         按 key 账本聚合（raw + cloud-equivalent）
后端事实源：Strata /metrics —— prompt_read=fresh 输入，reused=缓存前缀，
completion_tokens 含 reasoning（引擎实测），drafts 为投机内部量不计账。

运行（WU）：
  python C:\Users\WU\bin\qwen4api\qwen4api.py serve [--port 18805]
  python C:\Users\WU\bin\qwen4api\qwen4api.py key add <名称> [日当量上限]
  python C:\Users\WU\bin\qwen4api\qwen4api.py key list | key revoke <名> | key admin
"""
import argparse
import hashlib
import json
import os
import re
import secrets
import threading
import time
import urllib.request
import uuid

import psutil
from anyio.to_thread import run_sync
from fastapi import Body, FastAPI, Header, HTTPException, Request
from fastapi.responses import JSONResponse, StreamingResponse

HERE = os.path.dirname(os.path.abspath(__file__))
KEYS_F = os.path.join(HERE, "keys.json")
USAGE_F = os.path.join(HERE, "usage.jsonl")
WEIGHTS_F = os.path.join(HERE, "weights.json")
MASTER_F = os.path.join(HERE, "admin.key")

UPSTREAM = os.environ.get("Q4A_UPSTREAM", "http://<lan-ip>:8085")
MSI_SSH = os.environ.get("Q4A_MSI_SSH", "desktop-direct")
UP_KEY = open(os.path.expanduser(r"~\.config\wky\strata_api.key"), encoding="ascii").read().strip()
MODEL_DEFAULT = "qwen4-35b-a3b-ud-iq4_xs"
VERSION = "0.1.0"

CTX_TIERS = {  # 档位事实源：skill strata-local-llm（2026-12-06/07 实测）
    "128k": {"context": 131072, "kv": "int8", "decode_tok_s": 94, "prefill_tok_s": 2254,
             "use": "默认生产（StrataServeKeep 常驻）"},
    "256k": {"context": 262144, "kv": "int8", "decode_tok_s": 90, "prefill_tok_s": 1561,
             "use": "长文专用档，用完必须切回 128k"},
    "1m": {"context": 1048576, "kv": "k8v4", "decode_tok_s": 15.6, "prefill_tok_s": 950,
           "use": "SSD 流式，64GB RAM 才全速，未纳管"},
}
THINKING = {"levels": ["off", "low", "medium", "high"],
            "reasoning_budget_tokens_default": 512,
            "note": "reasoning 计入 completion_tokens；小预算+大上下文=空输出（Strata run-defaults 已限 512）"}

_lock = threading.Lock()
_sem = threading.Semaphore(1)  # Strata total_slots=1，网关侧串行化 + 排队
_state = {"started": time.time(), "requests": 0, "queued": 0,
          "metrics": (0.0, None), "ssh": (0.0, None)}


# ---------------------------------------------------------------- 工具
def load_json(path, default):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def master_key():
    if not os.path.exists(MASTER_F):
        k = "q4a-admin-" + secrets.token_hex(12)
        with open(MASTER_F, "w", encoding="ascii") as f:
            f.write(k)
    return open(MASTER_F, encoding="ascii").read().strip()


def sha(k):
    return hashlib.sha256(k.encode()).hexdigest()


def up_req(path, body=None, timeout=900, retries=2):
    """上游请求，422/502/网络瞬态退避重试（重启窗口已知行为）。"""
    data = json.dumps(body, ensure_ascii=False).encode() if body is not None else None
    hdr = {"Authorization": "Bearer " + UP_KEY, "Content-Type": "application/json"}
    last = None
    for i in range(retries):
        req = urllib.request.Request(UPSTREAM + path, data=data, headers=hdr,
                                     method="POST" if data else "GET")
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return json.loads(r.read().decode())
        except Exception as e:  # noqa: BLE001
            last = e
            if i < retries - 1:
                time.sleep(4)
    raise last


def metrics_cached(ttl=5):
    t, v = _state["metrics"]
    if v is None or time.time() - t > ttl:
        try:
            v = up_req("/metrics", timeout=10, retries=1)
        except Exception as e:  # noqa: BLE001
            v = {"_error": str(e)[:160]}
        _state["metrics"] = (time.time(), v)
    return v


def msi_ssh_cached(ttl=20):
    t, v = _state["ssh"]
    if v is None or time.time() - t > ttl:
        v = False
        try:
            import subprocess
            r = subprocess.run(["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=3",
                                MSI_SSH, "echo up"], capture_output=True, text=True, timeout=8,
                               creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            v = r.returncode == 0
        except Exception:  # noqa: BLE001
            pass
        _state["ssh"] = (time.time(), v)
    return v


# ---------------------------------------------------------------- 估算/压缩
CJK = re.compile(r"[\u3000-\u30ff\u3400-\u9fff\uf900-\ufaff\uff00-\uffef]")


def est_text(s):
    cjk = len(CJK.findall(s))
    return cjk + max(1, int((len(s) - cjk) / 3.6)) + 4


def est_messages(msgs, image_cost=512):
    n = 0
    for m in msgs:
        c = m.get("content")
        if isinstance(c, str):
            n += est_text(c)
        elif isinstance(c, list):
            for p in c:
                if p.get("type") == "text":
                    n += est_text(p.get("text", ""))
                elif p.get("type") == "image_url":
                    n += image_cost
        n += 4
    return n


def _summarize(text, budget=500):
    body = {"model": MODEL_DEFAULT,
            "messages": [{"role": "user", "content":
                          "把以下多轮对话压缩成中文要点摘要（保留事实/数字/路径/决定/未完事项，"
                          "不超过%d字，不要寒暄）：\n\n" % (budget * 2) + text[-12000:]}],
            "max_tokens": budget + 400, "temperature": 0.2, "stream": False}
    r = up_req("/v1/chat/completions", body, timeout=300)
    return r["choices"][0]["message"].get("content", "").strip()


def compress_messages(msgs, threshold, keep_tail=6, force=False):
    """保留 system + 最近 keep_tail 条；更早的中段折叠为一条摘要。"""
    est = est_messages(msgs)
    info = {"estimated_before": est, "estimated_after": est, "compressed": False,
            "messages_before": len(msgs), "messages_after": len(msgs), "threshold": threshold}
    if est <= threshold and not force:
        return msgs, info
    if len(msgs) <= keep_tail + 2:
        return msgs, info
    head = [m for m in msgs if m.get("role") == "system"][:1]
    rest = msgs[len(head):]
    keep = max(1, min(len(rest) - 2, keep_tail))
    fold = rest[:len(rest) - keep]
    if len(fold) < 2:
        return msgs, info
    plain = []
    for m in fold:
        c = m.get("content")
        if isinstance(c, list):
            c = " ".join(p.get("text", "") for p in c if p.get("type") == "text")[:1500]
        plain.append("[%s]: %s" % (m.get("role"), c))
    try:
        s = _summarize("\n".join(plain))
    except Exception:  # noqa: BLE001 压缩失败原样透传
        return msgs, info
    new = head + [{"role": "assistant", "content": "【qwen4api 自动上下文压缩】" + s}] + rest[len(fold):]
    info.update({"compressed": True, "estimated_after": est_messages(new),
                 "messages_after": len(new), "folded": len(fold)})
    return new, info


# ---------------------------------------------------------------- 账本/当量
def buckets_from_usage(u, est_in):
    if not u:
        return {"fresh_input": est_in, "cached_input": 0, "output": 0, "reasoning": 0}
    pt = u.get("prompt_tokens", 0) or 0
    cr = (u.get("prompt_tokens_details") or {}).get("cached_tokens", 0) or 0
    ct = u.get("completion_tokens", 0) or 0
    rs = (u.get("completion_tokens_details") or {}).get("reasoning_tokens", 0) or 0
    return {"fresh_input": max(pt - cr, 0), "cached_input": cr,
            "output": ct, "reasoning": rs, "prompt_tokens": pt, "completion_tokens": ct}


def equivalents(bk, weights):
    """三桶 -> 各口径加权当量。completion_tokens 已含 reasoning，不重复计。"""
    inp = bk["fresh_input"]
    cache = bk["cached_input"]
    out = bk["output"]
    res = {}
    for name, p in weights.get("presets", {}).items():
        res[name] = round(inp * p.get("input", 1) + cache * p.get("cache", 0.1)
                          + out * p.get("output", 3), 1)
    res["weighted_input_equiv"] = round(inp + cache * weights.get("cache_weight", 0.1)
                                        + out * weights.get("output_weight", 3), 1)
    return res


def ledger_append(rec):
    try:
        with _lock:
            with open(USAGE_F, "a", encoding="utf-8") as f:
                f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    except OSError:
        pass


def ledger_read(window_s=None):
    if not os.path.exists(USAGE_F):
        return []
    cutoff = (time.time() - window_s) if window_s else 0
    out = []
    with open(USAGE_F, encoding="utf-8") as f:
        for ln in f:
            try:
                r = json.loads(ln)
                if r.get("ts", 0) >= cutoff:
                    out.append(r)
            except ValueError:
                continue
    return out


def ledger_agg(rows):
    agg = {}
    for r in rows:
        d = agg.setdefault(r.get("key_name", "?"),
                           {"requests": 0, "fresh_input": 0, "cached_input": 0,
                            "output": 0, "reasoning": 0, "compressed": 0, "equivalents": {}})
        for f in ("fresh_input", "cached_input", "output", "reasoning"):
            d[f] += (r.get("buckets") or {}).get(f, 0)
        d["requests"] += 1
        d["compressed"] += 1 if r.get("compressed") else 0
        for eq, v in (r.get("equivalents") or {}).items():
            d["equivalents"][eq] = round(d["equivalents"].get(eq, 0) + v, 1)
    return agg


# ---------------------------------------------------------------- 鉴权
def get_keys():
    return load_json(KEYS_F, [])


def auth(authorization):
    if not authorization or not authorization.lower().startswith("bearer "):
        raise HTTPException(401, detail={"error": "missing bearer key",
                                         "hint": "Authorization: Bearer <q4a-key>"})
    k = sha(authorization.split(" ", 1)[1].strip())
    for e in get_keys():
        if e.get("sha") == k and e.get("enabled", True):
            return e
    if k == sha(master_key()):
        return {"id": "admin", "name": "admin", "admin": True, "limits": {}}
    raise HTTPException(401, detail={"error": "invalid or revoked key"})


# ---------------------------------------------------------------- 核心（线程内执行）
def core_chat(body, ent):
    weights = load_json(WEIGHTS_F, {"presets": {}})
    msgs = body.get("messages") or []
    stream = bool(body.get("stream"))
    xc = body.pop("x_qwen4api", None) or {}
    cap = CTX_TIERS["128k"]["context"]
    reserve = int(body.get("max_tokens") or 1024) + 4096
    threshold = int(xc.get("threshold_tokens") or max(8192, cap - reserve))
    mode = xc.get("compress", "auto")
    if mode in ("auto", "force"):
        msgs, cinfo = compress_messages(msgs, threshold,
                                        int(xc.get("keep_tail", 6)), force=(mode == "force"))
    else:
        cinfo = {"estimated_before": est_messages(msgs), "estimated_after": est_messages(msgs),
                 "compressed": False, "messages_before": len(msgs),
                 "messages_after": len(msgs), "threshold": threshold, "mode": "off"}
    body["messages"] = msgs
    body.setdefault("model", MODEL_DEFAULT)
    if stream:
        body["stream_options"] = {"include_usage": True}

    t0 = time.time()
    if not _sem.acquire(timeout=int(xc.get("queue_timeout", 1200))):
        raise HTTPException(503, {"error": "backend busy", "hint": "queue timeout"})
    queue_ms = round((time.time() - t0) * 1000)
    _state["queued"] += 1
    try:
        if stream:
            return StreamingResponse(_stream_relay(body, ent, cinfo, weights, t0, queue_ms),
                                     media_type="text/event-stream",
                                     headers={"X-Qwen4api-Context": json.dumps(cinfo, ensure_ascii=False)})
        res = up_req("/v1/chat/completions", body, timeout=int(xc.get("timeout", 900)))
        bk = buckets_from_usage(res.get("usage"), cinfo["estimated_before"])
        eq = equivalents(bk, weights)
        res["qwen4api"] = {"context": cinfo, "buckets": bk, "equivalents": eq,
                           "queue_ms": queue_ms, "total_ms": round((time.time() - t0) * 1000),
                           "key": ent.get("name"), "backend": _backend_quick()}
        ledger_append(_rec(ent, res.get("model"), bk, eq, cinfo, t0, stream=False,
                           finish=(res.get("choices") or [{}])[0].get("finish_reason")))
        return JSONResponse(res, headers={"X-Qwen4api-Context": json.dumps(cinfo, ensure_ascii=False)})
    except HTTPException:
        raise
    except Exception as e:  # noqa: BLE001
        raise HTTPException(502, {"error": "upstream failed", "msg": str(e)[:300]})
    finally:
        _state["queued"] -= 1
        _sem.release()


def _rec(ent, model, bk, eq, cinfo, t0, stream, finish=None):
    return {"ts": time.time(), "key_id": ent.get("id"), "key_name": ent.get("name"),
            "model": model, "buckets": bk, "equivalents": eq,
            "compressed": cinfo.get("compressed"), "est_before": cinfo.get("estimated_before"),
            "est_after": cinfo.get("estimated_after"), "queue_ms": cinfo.get("_q", 0),
            "total_ms": round((time.time() - t0) * 1000), "stream": stream, "finish": finish}


def _backend_quick():
    m = metrics_cached(ttl=2)
    hw = m.get("hardware", {})
    return {"vram_used_mb": round(hw.get("gpu_mem_used", 0) / 2 ** 20),
            "gpu_util": hw.get("gpu_util"), "tok_s_mean": (m.get("live") or {}).get("tok_s_mean"),
            "msi_busy": (m.get("live") or {}).get("state") in ("generating", "reading")}


def _stream_relay(body, ent, cinfo, weights, t0, queue_ms):
    data = json.dumps(body, ensure_ascii=False).encode()
    req = urllib.request.Request(UPSTREAM + "/v1/chat/completions", data=data,
                                 headers={"Authorization": "Bearer " + UP_KEY,
                                          "Content-Type": "application/json"})
    usage, nchars = None, 0
    try:
        with urllib.request.urlopen(req, timeout=900) as r:
            for line in r:
                s = line.decode("utf-8", "replace").strip()
                if s.startswith("data: ") and s[6:] != "[DONE]":
                    try:
                        c = json.loads(s[6:])
                        if c.get("usage"):
                            usage = c["usage"]
                        d = (c.get("choices") or [{}])[0].get("delta", {})
                        nchars += len(d.get("content") or "")
                    except ValueError:
                        pass
                yield line
    finally:
        bk = buckets_from_usage(usage, cinfo["estimated_before"])
        if usage is None:
            bk = {"fresh_input": cinfo["estimated_before"], "cached_input": 0,
                  "output": nchars, "reasoning": 0}
        eq = equivalents(bk, weights)
        meta = {"qwen4api": {"context": cinfo, "buckets": bk, "equivalents": eq,
                             "queue_ms": queue_ms, "total_ms": round((time.time() - t0) * 1000),
                             "key": ent.get("name"), "stream": True}}
        yield ("data: " + json.dumps(meta, ensure_ascii=False) + "\n\n").encode()
        yield b"data: [DONE]\n\n"
        ledger_append(_rec(ent, body.get("model"), bk, eq, cinfo, t0, stream=True))


# ---------------------------------------------------------------- 路由（薄壳）
app = FastAPI(title="qwen4api", version=VERSION)


@app.get("/health")
def health():
    m = metrics_cached()
    return {"ok": "_error" not in m, "service": "qwen4api", "version": VERSION,
            "upstream": UPSTREAM, "upstream_up": "_error" not in m,
            "engine_context": (m.get("engine") or {}).get("max_context"),
            "queue_busy": _state["queued"] > 0, "queue_depth": _state["queued"], "requests": _state["requests"],
            "uptime_s": round(time.time() - _state["started"])}


@app.get("/v1/models")
def models_route(authorization: str = Header(None)):
    ent = auth(authorization)
    return _models(ent)


def _models(ent):
    m = metrics_cached()
    eng = m.get("engine", {})
    try:
        base = up_req("/v1/models", timeout=10, retries=1)
    except Exception as e:  # noqa: BLE001
        base = {"object": "list", "data": [], "qwen4api_error": str(e)[:200]}
    for d in base.get("data", []):
        d["qwen4api"] = {
            "context_capacity": eng.get("max_context") or CTX_TIERS["128k"]["context"],
            "context_tiers": CTX_TIERS, "active_tier": "128k",
            "engine": {"version": eng.get("version"), "kv": eng.get("kv"),
                       "drafting": eng.get("drafting"), "spec_drafts": eng.get("spec"),
                       "expert_cache_mib": eng.get("expert_cache_mib")},
            "thinking": THINKING,
            "modalities": {"input": ["text", "image"], "output": ["text"]},
            "billing_model": {
                "buckets": ["fresh_input", "cached_input", "output(incl. reasoning)"],
                "weights_file": WEIGHTS_F,
                "local_cost": "电费口径 ~0.11 元/小时（满载 0.22kWh × 0.5 元），token 面价 0",
            },
        }
    return base


@app.get("/system/status")
def status_route(authorization: str = Header(None)):
    auth(authorization)
    return _status()


def _status():
    m = metrics_cached()
    eng = m.get("engine", {})
    hw = m.get("hardware", {})
    live = m.get("live", {})
    tot = m.get("totals", {})
    cap = eng.get("max_context") or CTX_TIERS["128k"]["context"]
    disk_free = {}
    for d in ("C:", "D:", "E:"):
        try:
            disk_free[d] = round(psutil.disk_usage(d + "\\").free / 2 ** 30, 1)
        except OSError:
            pass
    return {
        "context": {"capacity": cap, "tier": "128k-int8",
                    "live_slot": {"state": live.get("state"), "phase": live.get("phase"),
                                  "prompt_tokens": live.get("prompt_tokens"),
                                  "reused_prefix": live.get("reused"),
                                  "generated": live.get("generated"),
                                  "max_tokens": live.get("max_tokens")},
                    "utilization": round((live.get("prompt_tokens") or 0) / cap, 4)},
        "context_structure": {"note": "逐请求结构见每次 chat 响应 qwen4api.context；"
                                      "引擎滚动日志取 /metrics requests",
                              "engine_requests_last3": (m.get("requests") or [])[-3:]},
        "thinking": THINKING,
        "memory": {
            "wu": {"ram_used_mb": round(psutil.virtual_memory().used / 2 ** 20),
                   "ram_total_mb": round(psutil.virtual_memory().total / 2 ** 20),
                   "gateway_rss_mb": round(psutil.Process().memory_info().rss / 2 ** 20),
                   "disk_free_gb": disk_free},
            "msi": {"ram_used_gb": round(hw.get("ram_used", 0) / 2 ** 30, 2),
                    "ram_total_gb": round(hw.get("ram_total", 0) / 2 ** 30, 2),
                    "vram_used_mb": round(hw.get("gpu_mem_used", 0) / 2 ** 20),
                    "vram_total_mb": round(hw.get("gpu_mem_total", 0) / 2 ** 20),
                    "vram_free_mib": eng.get("vram_free_mib"),
                    "expert_cache_mib": eng.get("expert_cache_mib")},
        },
        "msi": {"power": "on" if msi_ssh_cached() else "off/unreachable",
                "host": "DESKTOP-VKOAE16", "ip": "<lan-ip>", "ssh_alias": MSI_SSH,
                "gpu_util": hw.get("gpu_util"), "gpu_temp": hw.get("gpu_temp"),
                "gpu_power_w": round(hw.get("gpu_power") or 0, 1), "cpu": hw.get("cpu"),
                "busy": live.get("state") in ("generating", "reading")},
        "engine": {"version": eng.get("version"), "kv": eng.get("kv"),
                   "drafting": eng.get("drafting"),
                   "totals": {"requests": tot.get("requests"),
                              "prompt_tokens": tot.get("prompt_tokens"),
                              "reused_prefix_tokens": tot.get("reused"),
                              "output_tokens": tot.get("output_tokens"),
                              "drafts_offered": tot.get("drafts_offered"),
                              "drafts_accepted": tot.get("drafts_accepted"),
                              "gpu_seconds": {"prefill": round((tot.get("prompt_ms") or 0) / 1000),
                                              "decode": round((tot.get("decode_ms") or 0) / 1000)}}},
        "gateway": {"requests": _state["requests"], "queued_now": _state["queued"],
                    "uptime_s": round(time.time() - _state["started"])},
    }


@app.post("/v1/keys")
def keys_admin(payload: dict = Body(...), x_q4a_key: str = Header(None),
               authorization: str = Header(None)):
    if x_q4a_key != master_key() and (not authorization or sha(authorization.split(" ", 1)[-1]) != sha(master_key())):
        raise HTTPException(403, "admin key required (X-Q4a-Key 或 Bearer admin)")
    act = payload.get("action")
    keys = get_keys()
    if act == "add":
        name = payload.get("name") or uuid.uuid4().hex[:6]
        k = "q4a-" + secrets.token_hex(16)
        e = {"id": uuid.uuid4().hex[:8], "name": name, "sha": sha(k), "created": time.time(),
             "enabled": True, "limits": {"daily_equiv": payload.get("daily_equiv", 0),
                                         "rpm": payload.get("rpm", 0)}}
        keys.append(e)
        with open(KEYS_F, "w", encoding="utf-8") as f:
            json.dump(keys, f, ensure_ascii=False, indent=1)
        return {"ok": True, "key": k, "id": e["id"], "name": name,
                "note": "key 仅此一次明文返回"}
    if act == "revoke":
        q = payload.get("name") or payload.get("id")
        n = 0
        for e in keys:
            if q in (e["name"], e["id"]):
                e["enabled"] = False
                n += 1
        with open(KEYS_F, "w", encoding="utf-8") as f:
            json.dump(keys, f, ensure_ascii=False, indent=1)
        return {"ok": n > 0, "revoked": n}
    if act == "list":
        return {"keys": [{k: v for k, v in e.items() if k != "sha"} for e in keys]}
    raise HTTPException(400, "action in add|revoke|list")


@app.post("/v1/chat/completions")
async def chat(request: Request):
    body = await request.json()
    ent = auth(request.headers.get("authorization"))
    if not body.get("messages"):
        raise HTTPException(400, "messages required")
    _state["requests"] += 1
    return await run_sync(core_chat, body, ent)


@app.get("/v1/usage")
def usage_route(window: str = "today", key: str = None, detail: int = 0,
                authorization: str = Header(None)):
    ent = auth(authorization)
    secs = {"today": 86400, "7d": 7 * 86400}.get(window) if window != "all" else None
    rows = ledger_read(secs)
    if not ent.get("admin"):
        rows = [r for r in rows if r.get("key_id") == ent.get("id")]
    elif key:
        rows = [r for r in rows if key in (r.get("key_id"), r.get("key_name"))]
    out = {"window": window, "requests": len(rows), "by_key": ledger_agg(rows)}
    if detail:
        out["last"] = rows[-int(detail):]
    return out


# ---------------------------------------------------------------- CLI
def cli():
    ap = argparse.ArgumentParser()
    sp = ap.add_subparsers(dest="cmd")
    v = sp.add_parser("serve")
    v.add_argument("--port", type=int, default=18805)
    v.add_argument("--host", default="0.0.0.0")
    k = sp.add_parser("key")
    k.add_argument("action", choices=["add", "list", "revoke", "admin"])
    k.add_argument("arg", nargs="?")
    k.add_argument("limit", nargs="?", type=int, default=0)
    a = ap.parse_args()
    if a.cmd == "serve":
        import uvicorn
        uvicorn.run(app, host=a.host, port=a.port, log_level="warning")
    elif a.cmd == "key":
        if a.action == "add":
            keys = get_keys()
            name = a.arg or uuid.uuid4().hex[:6]
            key = "q4a-" + secrets.token_hex(16)
            e = {"id": uuid.uuid4().hex[:8], "name": name, "sha": sha(key),
                 "created": time.time(), "enabled": True,
                 "limits": {"daily_equiv": a.limit, "rpm": 0}}
            keys.append(e)
            with open(KEYS_F, "w", encoding="utf-8") as f:
                json.dump(keys, f, ensure_ascii=False, indent=1)
            print(json.dumps({"key": key, "id": e["id"], "name": name,
                              "note": "仅此一次明文显示"}, ensure_ascii=True))
        elif a.action == "revoke":
            keys = get_keys()
            n = 0
            for e in keys:
                if a.arg in (e["name"], e["id"]):
                    e["enabled"] = False
                    n += 1
            with open(KEYS_F, "w", encoding="utf-8") as f:
                json.dump(keys, f, ensure_ascii=False, indent=1)
            print("revoked:", n)
        elif a.action == "list":
            print(json.dumps([{k: v for k, v in e.items() if k != "sha"}
                              for e in get_keys()], ensure_ascii=False, indent=1))
        else:
            print(master_key())
    else:
        print(__doc__)


if __name__ == "__main__":
    cli()
