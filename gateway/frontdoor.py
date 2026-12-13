# -*- coding: utf-8 -*-
"""frontdoor.py — P0 对外 OpenAI 兼容入口（WU :18807）

职责（P0）：
  - Bearer API key 校验（sha256 存储，明文只显示一次）、模型白名单、RPM/日请求/成本配额
  - 标准 OpenAI 错误码：401/403/429/400/413/503/504
  - 模型 adapter 骨架：DeepSeek-Flash（example-upstream）与 Qwen4（经 qwen4api:18805）
  - DSF 直答（stream / non-stream），失败可回退 Qwen
  - 请求 ID、usage 账本（JSONL）、/health、/v1/models、/v1/usage
  - 预扣成本（pre-spend reservation）+ 结算，防并发超支

设计复用（详见 P0_开源复用笔记.md）：
  - LiteLLM virtual key 字段：models / rpm_limit / max_budget / budget_duration / blocked
  - LiteLLM 预扣预算（optimistic pre-spend reservation）
  - New API：identity/authz/routing/accounting 分层；key 同时受 group+model 限制
  - OpenAI error envelope: {error:{message,type,param,code}}

启动：
  python frontdoor.py serve --port 18807
  python frontdoor.py key add test --models dsf,qwen4 --rpm 60 --daily 1000 --cost 5
  python frontdoor.py key list
  python frontdoor.py key revoke <id>
"""
import argparse
import asyncio
import collections
import hashlib
import hmac
import json
import logging
import os
import re
import secrets
import sys
import threading
import time
import uuid
from pathlib import Path

import httpx
import uvicorn
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, StreamingResponse, Response

BASE = Path(__file__).resolve().parent
CONFIG_F = BASE / "frontdoor_config.json"
KEYS_F = BASE / "frontdoor_keys.json"
ADMIN_F = BASE / "frontdoor_admin.key"
USAGE_F = BASE / "frontdoor_usage.jsonl"
LOG_F = BASE / "frontdoor.log"
QUOTA_F = BASE / "frontdoor_quota.json"

DEFAULT_CONFIG = {
    "version": "p0",
    "adapters": {
        "dsf": {
            "kind": "openai",
            "base_url": "https://<upstream-base-url>/v1",
            "api_key_file": str(Path.home() / ".config" / "wky" / "example-upstream_key.txt"),
            "model": "deepseek-v4.1-flash",
            "timeout_s": 180,
            "max_context": 128000,
            "default_max_tokens": 2048,
            "pricing": {"in_per_m": 0.0, "out_per_m": 0.0},
        },
        "qwen4": {
            "kind": "openai",
            "base_url": "http://127.0.0.1:18805/v1",
            "api_key_file": str(BASE / ".selftest_key"),
            "model": "qwen4-35b-a3b-ud-iq4_xs",
            "timeout_s": 900,
            "max_context": 131072,
            "default_max_tokens": 1024,
            "health_url": "http://127.0.0.1:18805/health",
            "pricing": {"in_per_m": 0.0, "out_per_m": 0.0},
        },
        "auto": {
            "kind": "auto",
            "base_url": "http://127.0.0.1:18805/v1",
            "api_key_file": str(BASE / ".selftest_key"),
            "model": "qwen4-35b-a3b-ud-iq4_xs",
            "timeout_s": 900,
            "max_context": 1048576,
            "default_max_tokens": 2048,
            "health_url": "http://127.0.0.1:18805/health",
            "planner": "dsf",
            "worker": "qwen4",
            "pricing": {"in_per_m": 0.0, "out_per_m": 0.0},
        },
    },
    "routes": {
        "dsf": "dsf",
        "deepseek-flash": "dsf",
        "deepseek": "dsf",
        "deepseek-v4.1-flash": "dsf",
        "qwen4": "qwen4",
        "qwen4-35b-a3b-ud-iq4_xs": "qwen4",
        "auto": "auto",
    },
    "default_model": "dsf",
    "fallback_to_qwen": True,
    "limits": {"default_rpm": 60, "default_daily": 1000, "default_max_cost_yuan": 5.0},
}

log = logging.getLogger("frontdoor")


# ------------------------------------------------------------------ 基础
def load_json(path, default):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except Exception:
        return default


def save_json(path, obj):
    p = Path(path)
    tmp = p.with_suffix(p.suffix + ".tmp")
    tmp.write_text(json.dumps(obj, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, p)


def sha(s):
    return hashlib.sha256(s.encode("utf-8")).hexdigest()


def now():
    return time.time()


def today():
    return time.strftime("%Y-%m-%d")


def seconds_to_midnight():
    t = time.localtime()
    return max(1, 24 * 3600 - (t.tm_hour * 3600 + t.tm_min * 60 + t.tm_sec))


def ensure_files():
    if not CONFIG_F.exists():
        save_json(CONFIG_F, DEFAULT_CONFIG)
    if not KEYS_F.exists():
        save_json(KEYS_F, [])
    if not ADMIN_F.exists():
        ADMIN_F.write_text(secrets.token_hex(24), encoding="utf-8")
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
        handlers=[logging.FileHandler(LOG_F, encoding="utf-8"), logging.StreamHandler()],
    )


def config():
    cfg = load_json(CONFIG_F, DEFAULT_CONFIG)
    # shallow merge defaults for forward compatibility
    out = json.loads(json.dumps(DEFAULT_CONFIG))
    out.update(cfg or {})
    return out


def adapter_key(ad):
    try:
        return Path(ad["api_key_file"]).read_text(encoding="utf-8").strip()
    except Exception:
        return ""


class OAIError(Exception):
    def __init__(self, status, code, message, err_type="invalid_request_error",
                 param=None, retry_after=None):
        self.status = status
        self.code = code
        self.message = message
        self.err_type = err_type
        self.param = param
        self.retry_after = retry_after


# ------------------------------------------------------------------ 配额
class Quota:
    """In-memory sliding window + daily counters + cost reservation (single node)."""

    def __init__(self):
        self.lock = threading.Lock()
        self.rpm = collections.defaultdict(collections.deque)  # key_id -> timestamps
        self.day = today()
        self.daily = collections.Counter()      # key_id -> requests today
        self.used_cost = collections.defaultdict(float)  # key_id -> yuan today
        self.reserved = collections.defaultdict(float)
        self._load()

    def _load(self):
        q = load_json(QUOTA_F, {})
        if q.get("day") == self.day:
            self.daily = collections.Counter({k: int(v) for k, v in (q.get("daily") or {}).items()})
            self.used_cost = collections.defaultdict(float, q.get("used_cost") or {})

    def _save(self):
        save_json(QUOTA_F, {"day": self.day, "daily": dict(self.daily),
                            "used_cost": {k: round(v, 6) for k, v in self.used_cost.items()}})

    def _roll(self):
        if today() != self.day:
            self.day = today()
            self.daily.clear()
            self.used_cost.clear()
            self.reserved.clear()

    def check_and_reserve(self, key, est_cost):
        with self.lock:
            self._roll()
            kid = key["id"]
            # RPM
            dq = self.rpm[kid]
            cutoff = now() - 60
            while dq and dq[0] < cutoff:
                dq.popleft()
            if key.get("rpm", 0) and len(dq) >= int(key["rpm"]):
                wait = max(1, int(60 - (now() - dq[0])) + 1)
                raise OAIError(429, "rate_limit_exceeded",
                               f"rpm limit exceeded ({key['rpm']}/min)", "rate_limit_error",
                               retry_after=str(wait))
            # daily requests
            if key.get("daily", 0) and self.daily[kid] >= int(key["daily"]):
                raise OAIError(429, "quota_exceeded",
                               f"daily request quota exceeded ({key['daily']}/day)",
                               "insufficient_quota",
                               retry_after=str(seconds_to_midnight()))
            # cost
            cap = float(key.get("max_cost_yuan", 0) or 0)
            if cap > 0 and (self.used_cost[kid] + self.reserved[kid] + est_cost) > cap:
                raise OAIError(429, "quota_exceeded",
                               f"cost quota exceeded (cap {cap} yuan/day)",
                               "insufficient_quota",
                               retry_after=str(seconds_to_midnight()))
            dq.append(now())
            self.daily[kid] += 1
            self.reserved[kid] += est_cost
            return est_cost

    def settle(self, kid, reserved, actual_cost):
        with self.lock:
            self.reserved[kid] = max(0.0, self.reserved[kid] - reserved)
            self.used_cost[kid] += actual_cost
            self._save()


QUOTA = Quota()
LAST_413 = {}


def _record_413(rid, code, model="", adapter="", pt_est=None, max_tokens=None,
                max_context=None, body_bytes=None, action="reject"):
    global LAST_413
    LAST_413 = {"at": time.strftime("%F %T"), "rid": rid, "code": code,
                "model": model, "adapter": adapter, "pt_est": pt_est,
                "max_tokens": max_tokens, "max_context": max_context,
                "body_bytes": body_bytes, "action": action}
    log_event("413", **LAST_413)


def estimate_tokens(text):
    # CJK ~1 char/token; others ~3.6 chars/token (qwen4api calibration ballpark)
    cjk = sum(1 for ch in text if "\u4e00" <= ch <= "\u9fff")
    other = max(0, len(text) - cjk)
    return int(cjk + other / 3.6) + 4


def estimate_messages_tokens(messages):
    return sum(estimate_tokens(str(m.get("content", ""))) for m in messages)


def cost_of(adapter, pt, ct):
    pr = adapter.get("pricing") or {}
    return (pt / 1e6) * float(pr.get("in_per_m", 0)) + (ct / 1e6) * float(pr.get("out_per_m", 0))


def log_usage(rec):
    try:
        with open(USAGE_F, "a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    except Exception:
        pass


def log_event(event, **kw):
    log.info(json.dumps({"event": event, "ts": round(now(), 3), **kw}, ensure_ascii=False))


def pick_key(request):
    auth = request.headers.get("authorization", "")
    if not auth or not auth.lower().startswith("bearer "):
        raise OAIError(401, "missing_api_key", "missing bearer api key",
                       "authentication_error")
    raw = auth.split(" ", 1)[1].strip()
    h = sha(raw)
    for e in load_json(KEYS_F, []):
        if e.get("sha") == h:
            if not e.get("enabled", True):
                raise OAIError(401, "invalid_api_key", "api key is revoked",
                               "authentication_error")
            return e
    raise OAIError(401, "invalid_api_key", "invalid api key", "authentication_error")


def route_model(cfg, key, requested):
    name = requested or cfg.get("default_model", "dsf")
    adapter_name = (cfg.get("routes") or {}).get(name)
    if not adapter_name:
        raise OAIError(403, "insufficient_scope", f"model '{name}' is not available",
                       "permission_error", param="model")
    allowed = key.get("models") or []
    if allowed and name == "auto":
        ok = "auto" in allowed or {"dsf", "qwen4"}.issubset(set(allowed))
    else:
        ok = (not allowed) or adapter_name in allowed or name in allowed
    if not ok:
        raise OAIError(403, "insufficient_scope",
                       f"api key is not allowed to use model '{name}'",
                       "permission_error", param="model")
    ad = (cfg.get("adapters") or {}).get(adapter_name)
    if not ad:
        raise OAIError(503, "backend_unavailable", f"adapter '{adapter_name}' is not configured",
                       "server_error")
    return name, adapter_name, ad


# ------------------------------------------------------------------ App
app = FastAPI(title="qwen4 frontdoor (P0)", version="0.1.0")


@app.exception_handler(OAIError)
async def oai_error_handler(request: Request, exc: OAIError):
    body = {"error": {"message": exc.message, "type": exc.err_type,
                      "param": exc.param, "code": exc.code,
                      "request_id": getattr(request.state, "rid", None)}}
    headers = {"X-Request-Id": getattr(request.state, "rid", "")}
    if getattr(request.state, "fallback_to", None):
        headers["X-Fallback"] = request.state.fallback_to
    if exc.retry_after:
        headers["Retry-After"] = exc.retry_after
    payload = json.dumps(body, ensure_ascii=False).encode("utf-8")
    headers["Content-Length"] = str(len(payload))
    return Response(content=payload, status_code=exc.status,
                    media_type="application/json", headers=headers)


@app.exception_handler(Exception)
async def generic_error_handler(request: Request, exc: Exception):
    rid = getattr(request.state, "rid", "")
    log_event("unhandled", rid=rid, error=type(exc).__name__, msg=str(exc)[:200])
    body = {"error": {"message": f"internal error: {type(exc).__name__}",
                      "type": "server_error", "param": None,
                      "code": "internal_error", "request_id": rid}}
    payload = json.dumps(body, ensure_ascii=False).encode("utf-8")
    return Response(content=payload, status_code=500, media_type="application/json",
                    headers={"Content-Length": str(len(payload)),
                             "X-Request-Id": rid})


@app.middleware("http")
async def rid_middleware(request: Request, call_next):
    request.state.rid = "req_" + uuid.uuid4().hex[:16]
    t0 = now()
    resp = await call_next(request)
    resp.headers["X-Request-Id"] = request.state.rid
    resp.headers["X-Frontdoor-Version"] = "p0"
    log_event("http", rid=request.state.rid, method=request.method,
              path=request.url.path, status=resp.status_code,
              ms=int((now() - t0) * 1000))
    return resp


_health_cache = {"ts": 0.0, "data": None}


async def adapter_health(cfg):
    if _health_cache["data"] and time.time() - _health_cache["ts"] < 15:
        return _health_cache["data"]
    out = {}
    async with httpx.AsyncClient(timeout=8) as cli:
        for name, ad in (cfg.get("adapters") or {}).items():
            key = adapter_key(ad)
            url = ad.get("health_url") or (ad["base_url"].rstrip("/") + "/models")
            t = 3 if name == "qwen4" else 8
            try:
                r = await cli.get(url, headers={"Authorization": "Bearer " + key}, timeout=t)
                out[name] = {"up": r.status_code < 500, "status": r.status_code,
                             "model": ad.get("model")}
            except Exception as e:
                out[name] = {"up": False, "error": type(e).__name__, "model": ad.get("model")}
    _health_cache["ts"], _health_cache["data"] = time.time(), out
    return out


@app.get("/health")
async def health():
    cfg = config()
    ah = await adapter_health(cfg)
    for name, ad in (cfg.get("adapters") or {}).items():
        if name in ah:
            ah[name]["max_context"] = ad.get("max_context")
    q = await _qwen_queue()
    return {"ok": True, "service": "frontdoor", "version": "p0",
            "time": time.strftime("%F %T"), "adapters": ah,
            "last_413": LAST_413,
            "queue_depth": q.get("queued_now", q.get("requests")),
            "queue": q}


@app.get("/v1/models")
async def models(request: Request):
    key = pick_key(request)
    cfg = config()
    allowed = key.get("models") or []
    data = []
    for name, aname in (cfg.get("routes") or {}).items():
        if allowed and name == "auto":
            ok = "auto" in allowed or {"dsf", "qwen4"}.issubset(set(allowed))
        else:
            ok = (not allowed) or aname in allowed or name in allowed
        if not ok:
            continue
        ad = (cfg.get("adapters") or {}).get(aname) or {}
        data.append({"id": name, "object": "model", "created": 0,
                     "owned_by": aname, "context_length": ad.get("max_context")})
    return {"object": "list", "data": data}


@app.get("/v1/usage")
async def usage(request: Request):
    key = pick_key(request)
    day = request.query_params.get("day") or today()
    totals = {"requests": 0, "prompt_tokens": 0, "completion_tokens": 0,
              "cost_yuan": 0.0}
    try:
        for line in USAGE_F.read_text(encoding="utf-8", errors="replace").splitlines():
            try:
                o = json.loads(line)
            except Exception:
                continue
            if o.get("key_id") != key["id"] or not str(o.get("ts", "")).startswith(day):
                continue
            totals["requests"] += 1
            totals["prompt_tokens"] += int(o.get("prompt_tokens") or 0)
            totals["completion_tokens"] += int(o.get("completion_tokens") or 0)
            totals["cost_yuan"] += float(o.get("cost_yuan") or 0)
    except FileNotFoundError:
        pass
    totals["cost_yuan"] = round(totals["cost_yuan"], 6)
    totals["day"] = day
    return totals


def parse_body(raw):
    try:
        body = json.loads(raw.decode("utf-8"))
    except Exception:
        raise OAIError(400, "invalid_request", "request body must be valid JSON")
    if not isinstance(body, dict):
        raise OAIError(400, "invalid_request", "request body must be a JSON object")
    msgs = body.get("messages")
    if not isinstance(msgs, list) or not msgs:
        raise OAIError(400, "invalid_request", "messages must be a non-empty array",
                       param="messages")
    for m in msgs:
        if not isinstance(m, dict) or "role" not in m or "content" not in m:
            raise OAIError(400, "invalid_request", "each message needs role and content",
                           param="messages")
    return body


async def upstream_error(resp):
    txt = (await resp.aread()).decode("utf-8", errors="replace")[:800]
    if resp.status_code == 429:
        raise OAIError(429, "upstream_rate_limited", "upstream rate limited",
                       "rate_limit_error", retry_after=resp.headers.get("retry-after"))
    if resp.status_code in (401, 403):
        raise OAIError(503, "backend_unavailable", "adapter authentication failed",
                       "server_error")
    if resp.status_code == 400:
        raise OAIError(400, "invalid_request", f"upstream rejected request: {txt}",
                       "invalid_request_error")
    raise OAIError(503, "backend_unavailable",
                   f"upstream error {resp.status_code}: {txt}", "server_error")


def upstream_headers(ad):
    return {"Authorization": "Bearer " + adapter_key(ad),
            "Content-Type": "application/json"}


async def do_nonstream(cfg, key, body, adapter_name, ad, rid):
    if adapter_name == "auto":
        return await auto_nonstream(cfg, key, body, ad, rid)
    url = ad["base_url"].rstrip("/") + "/chat/completions"
    body = dict(body)
    body["model"] = ad.get("model")
    body["stream"] = False
    timeout = httpx.Timeout(connect=10, read=float(ad.get("timeout_s", 180)),
                            write=30, pool=10)
    pt_est = estimate_messages_tokens(body["messages"])
    ct_max = int(body.get("max_tokens") or ad.get("default_max_tokens") or 1024)
    reserved = QUOTA.check_and_reserve(key, cost_of(ad, pt_est, ct_max))
    t0 = now()
    try:
        async with httpx.AsyncClient(timeout=timeout) as cli:
            r = await cli.post(url, json=body, headers=upstream_headers(ad))
            if r.status_code != 200:
                await upstream_error(r)
            data = r.json()
    except OAIError:
        QUOTA.settle(key["id"], reserved, 0.0)
        raise
    except httpx.TimeoutException:
        QUOTA.settle(key["id"], reserved, 0.0)
        raise OAIError(504, "upstream_timeout", "upstream timed out", "server_error")
    except Exception as e:
        QUOTA.settle(key["id"], reserved, 0.0)
        raise OAIError(503, "backend_unavailable", f"upstream unavailable: {type(e).__name__}",
                       "server_error")
    u = data.get("usage") or {}
    pt = int(u.get("prompt_tokens") or pt_est)
    ct = int(u.get("completion_tokens") or 0)
    cost = cost_of(ad, pt, ct)
    QUOTA.settle(key["id"], reserved, cost)
    log_usage({"ts": time.strftime("%F %T"), "rid": rid, "key_id": key["id"],
               "model": body["model"], "adapter": adapter_name, "stream": False,
               "prompt_tokens": pt, "completion_tokens": ct,
               "reasoning_tokens": (u.get("completion_tokens_details") or {}).get("reasoning_tokens", 0),
               "cached_tokens": (u.get("prompt_tokens_details") or {}).get("cached_tokens", 0),
               "cost_yuan": round(cost, 6), "ms": int((now() - t0) * 1000),
               "status": 200})
    return JSONResponse(data, headers={"X-Request-Id": rid,
                                       "X-Model": str(body["model"]),
                                       "X-Adapter": adapter_name})


def _extract_json(text: str) -> dict:
    text = str(text or "")
    for m in re.findall(r"```(?:json)?\s*([\s\S]*?)```", text):
        try:
            o = json.loads(m)
            if isinstance(o, dict):
                return o
        except Exception:
            pass
    try:
        o = json.loads(text)
        return o if isinstance(o, dict) else {}
    except Exception:
        return {}


def _split_large_messages(messages: list[dict], chunk_chars: int = 12000) -> list[dict]:
    """把单条超大 user 消息切成多段，让 qwen4api 的 fold 逻辑有机会工作。"""
    out = []
    for m in messages or []:
        c = m.get("content")
        if isinstance(c, str) and len(c) > chunk_chars and not m.get("tool_calls"):
            for i in range(0, len(c), chunk_chars):
                nm = dict(m)
                nm["content"] = c[i:i + chunk_chars]
                out.append(nm)
        else:
            out.append(m)
    return out


async def _qwen_queue() -> dict:
    try:
        async with httpx.AsyncClient(timeout=5) as cli:
            r = await cli.get("http://127.0.0.1:18805/health")
        j = r.json()
        qd = j.get("queue_depth")
        if qd is None:
            qd = j.get("queued_now")
        if qd is None:
            # qwen4api /health 老版本不含 queue_depth；用 /system/status 的 gateway.queued_now 补
            try:
                key = (BASE / "admin.key").read_text(encoding="ascii").strip()
                async with httpx.AsyncClient(timeout=3) as c2:
                    st = (await c2.get("http://127.0.0.1:18805/system/status",
                                       headers={"Authorization": "Bearer " + key})).json()
                qd = ((st.get("gateway") or {}).get("queued_now"))
            except Exception:
                qd = None
        if qd is None:
            qd = j.get("requests")
        return {"queue_busy": bool(j.get("queue_busy")), "queued_now": qd,
                "requests": j.get("requests"),
                "upstream_up": bool(j.get("upstream_up"))}
    except Exception as e:
        return {"queue_busy": None, "error": type(e).__name__}


async def auto_plan(cfg, body: dict) -> tuple[dict, dict]:
    """DSF 先理解/调度；不执行任务主体。"""
    ad = (cfg.get("adapters") or {}).get("dsf") or {}
    q = await _qwen_queue()
    msgs = body.get("messages") or []
    tail = []
    for m in msgs[-4:]:
        c = str(m.get("content") or "")
        tail.append({"role": m.get("role") or "user", "content": c[:6000]})
    sys = (
        "你是 Qwen4 网关的管理员/理解员/调度员（DSF），不是任务执行者。"
        "先理解用户需求，判断是否需要多模型方案咨询，再把主体任务分配给 Qwen4。"
        "不要直接完成主体内容，不要编造；只输出一个 JSON 对象。\n"
        "字段：intent(一句话), task_brief(给Qwen4的窄任务书，含输出格式), "
        "target(固定qwen4), need_consult(bool), consult_topics(list), "
        "queue_note(当前排队/预计), risks(list), answer_format(str)。\n"
        "当前 Qwen 队列：" + json.dumps(q, ensure_ascii=False)
    )
    plan_body = {"model": ad.get("model"), "stream": False,
                 "messages": [{"role": "system", "content": sys}] + tail,
                 "max_tokens": 448, "temperature": 0.0}
    t0 = now()
    # 180s：DSF 为非流式请求，read timeout = 等待完整生成的时长；reasoning max + 长 tail
    # （4×6000 字符）可能超 75s，曾表现为 auto stream failed: ReadTimeout。
    async with httpx.AsyncClient(timeout=httpx.Timeout(180, connect=8)) as cli:
        r = await cli.post(ad["base_url"].rstrip("/") + "/chat/completions",
                           json=plan_body, headers=upstream_headers(ad))
    if r.status_code != 200:
        raise OAIError(503, "planner_unavailable", f"DSF planner {r.status_code}", "server_error")
    j = r.json()
    msg = ((j.get("choices") or [{}])[0].get("message") or {})
    content = msg.get("content") or ""
    plan = _extract_json(content)
    if not plan:
        plan = {"intent": "理解用户任务并分配 Qwen4", "task_brief": content[:1200],
                "target": "qwen4", "need_consult": False, "consult_topics": [],
                "queue_note": json.dumps(q, ensure_ascii=False), "risks": [],
                "answer_format": "按用户要求"}
    plan["queue"] = q
    plan["planner_ms"] = int((now() - t0) * 1000)
    plan["planner_usage"] = j.get("usage") or {}
    return plan, plan["planner_usage"]


async def auto_worker(cfg, body: dict, plan: dict) -> tuple[dict, dict]:
    ad = (cfg.get("adapters") or {}).get("qwen4") or {}
    brief = {k: plan.get(k) for k in ("intent", "task_brief", "answer_format", "risks")}
    sys = ("你是本地 Qwen4 执行代理。管理员 DSF 已完成需求理解与任务分配，"
           "你只执行主体任务，不重新调度、不质疑管理员。\n"
           "管理员任务书：" + json.dumps(brief, ensure_ascii=False)[:5000])
    wb = dict(body)
    wb["model"] = ad.get("model")
    wb["stream"] = False
    wb["messages"] = [{"role": "system", "content": sys}] + list(body.get("messages") or [])
    wb["x_qwen4api"] = {**(body.get("x_qwen4api") or {}), "compress": "auto"}
    if estimate_messages_tokens(wb["messages"]) > 110000:
        wb["messages"] = _split_large_messages(wb["messages"])
    wb.setdefault("max_tokens", int(ad.get("default_max_tokens") or 2048))
    async with httpx.AsyncClient(timeout=httpx.Timeout(float(ad.get("timeout_s", 900)), connect=10)) as cli:
        r = await cli.post(ad["base_url"].rstrip("/") + "/chat/completions",
                           json=wb, headers=upstream_headers(ad))
    if r.status_code != 200:
        await upstream_error(r)
    data = r.json()
    return data, data.get("usage") or {}


def _sse_client_frame(line: str) -> bool:
    """只放行 OpenAI 客户端可校验的 SSE data 帧。

    qwen4api 会在流末尾额外发 `data: {"qwen4api": {...}}` 统计帧；它没有
    `choices`/`error`，严格客户端（ZCode 的 Zod schema）会把它当模型响应校验，
    报 `AI_TypeValidationError` / `TerminalStreamChunkError`。这里统一过滤。
    """
    if not line.startswith("data:"):
        return True
    payload = line[5:].strip()
    if payload == "[DONE]":
        return True
    try:
        obj = json.loads(payload)
    except Exception:
        return False
    return isinstance(obj, dict) and ("choices" in obj or "error" in obj)


async def _heartbeat_wait(task, interval=5.0):
    """等待 task 完成，期间每 interval 秒让调用方发一次 SSE 心跳。

    yield False=超时（发心跳），yield True=task 已完成；task 的异常照常抛出。
    用 shield 防止 wait_for 取消底层任务（planner/上游连接必须继续跑）。
    """
    while True:
        try:
            await asyncio.wait_for(asyncio.shield(task), timeout=interval)
            yield True
            return
        except asyncio.TimeoutError:
            yield False


async def _iter_lines_with_heartbeat(aiter, interval=5.0):
    """逐行读取上游 SSE；超过 interval 没有新行时 yield (None) 让调用方发心跳。

    不能每轮新建 __anext__ task，否则超时后旧 task 仍在跑，会并发消费同一
    async iterator。这里始终复用同一个 next_task。
    """
    next_task = asyncio.create_task(aiter.__anext__())
    try:
        while True:
            try:
                line = await asyncio.wait_for(asyncio.shield(next_task), timeout=interval)
            except asyncio.TimeoutError:
                yield None
                continue
            except StopAsyncIteration:
                return
            yield line
            next_task = asyncio.create_task(aiter.__anext__())
    finally:
        if not next_task.done():
            next_task.cancel()


def auto_prefix(plan: dict) -> str:
    q = plan.get("queue") or {}
    qn = plan.get("queue_note") or f"requests={q.get('requests', '?')}, queue_busy={q.get('queue_busy')}"
    cw = plan.get("context_window")
    ct = f"上下文 {int(cw)//1048576}M" if isinstance(cw, int) and cw >= 1048576 else "上下文 128K"
    lines = [f"【管理员 DSF】{plan.get('intent') or '已理解任务'}",
             f"分配：Qwen4；{ct}；排队：{'忙' if q.get('queue_busy') else '空闲'}（{qn}）"]
    if plan.get("need_consult"):
        lines.append("咨询：" + "、".join(plan.get("consult_topics") or [])[:300])
    return "\n".join(lines) + "\n\n【Qwen4 执行】\n"


async def auto_nonstream(cfg, key, body, ad, rid):
    pt_est = estimate_messages_tokens(body.get("messages") or [])
    ct_max = int(body.get("max_tokens") or ad.get("default_max_tokens") or 2048)
    reserved = QUOTA.check_and_reserve(key, cost_of(ad, pt_est, ct_max))
    t0 = now()
    try:
        plan, pu = await auto_plan(cfg, body)
        data, wu = await auto_worker(cfg, body, plan)
    except OAIError:
        QUOTA.settle(key["id"], reserved, 0.0)
        raise
    except httpx.TimeoutException:
        QUOTA.settle(key["id"], reserved, 0.0)
        raise OAIError(504, "upstream_timeout", "auto chain timed out", "server_error")
    except Exception as e:
        QUOTA.settle(key["id"], reserved, 0.0)
        raise OAIError(503, "backend_unavailable", f"auto chain failed: {type(e).__name__}",
                       "server_error")
    pt = int(pu.get("prompt_tokens") or 0) + int(wu.get("prompt_tokens") or 0)
    ct = int(pu.get("completion_tokens") or 0) + int(wu.get("completion_tokens") or 0)
    QUOTA.settle(key["id"], reserved, cost_of(ad, pt, ct))
    log_usage({"ts": time.strftime("%F %T"), "rid": rid, "key_id": key["id"],
               "model": "auto", "adapter": "auto", "stream": False,
               "prompt_tokens": pt, "completion_tokens": ct,
               "reasoning_tokens": int((wu.get("completion_tokens_details") or {}).get("reasoning_tokens") or 0),
               "cached_tokens": int((wu.get("prompt_tokens_details") or {}).get("cached_tokens") or 0),
               "cost_yuan": round(cost_of(ad, pt, ct), 6),
               "ms": int((now() - t0) * 1000), "status": 200})
    content = ""
    plan["context_window"] = ad.get("max_context")
    try:
        content = data["choices"][0]["message"].get("content") or ""
        data["choices"][0]["message"]["content"] = auto_prefix(plan) + content
    except Exception:
        pass
    data["model"] = "auto"
    plan["context_window"] = ad.get("max_context")
    data["auto"] = {"plan": plan, "planner_usage": pu, "worker_usage": wu,
                    "context_window": ad.get("max_context"),
                    "planner_ms": plan.get("planner_ms"), "total_ms": int((now() - t0) * 1000)}
    return JSONResponse(data, headers={"X-Request-Id": rid, "X-Model": "auto",
                                       "X-Adapter": "auto", "X-Auto-Plan": "1"})


async def auto_stream(cfg, key, body, ad, rid):
    """先发 DSF 调度前缀，再透传 Qwen4 流；先返回 SSE，计划在生成器里做。"""
    pt_est = estimate_messages_tokens(body.get("messages") or [])
    ct_max = int(body.get("max_tokens") or ad.get("default_max_tokens") or 2048)
    reserved = QUOTA.check_and_reserve(key, cost_of(ad, pt_est, ct_max))
    t0 = now()

    async def gen():
        wad = (cfg.get("adapters") or {}).get("qwen4") or {}
        cli = None
        r = None
        plan_task = None
        send_task = None
        phase = "planner"          # 超时/异常帧里标注断在哪一段，便于对账
        pt, ct = 0, 0
        try:
            # 先发一个注释帧：ZCode 的空闲 stream 超时约 20s，必须先落第一字节。
            yield ": keep-alive\n\n"
            plan_task = asyncio.create_task(auto_plan(cfg, body))
            async for done in _heartbeat_wait(plan_task):
                if not done:
                    yield ": keep-alive\n\n"
            plan, pu = await plan_task
            pt += int(pu.get("prompt_tokens") or 0)
            ct += int(pu.get("completion_tokens") or 0)
            plan["context_window"] = ad.get("max_context")
            prefix = auto_prefix(plan)
            first = {"id": rid, "object": "chat.completion.chunk", "created": int(time.time()),
                     "model": "auto", "choices": [{"index": 0, "delta": {"role": "assistant",
                     "content": prefix}, "finish_reason": None}]}
            yield "data: " + json.dumps(first, ensure_ascii=False) + "\n\n"
            phase = "worker"
            brief = {k: plan.get(k) for k in ("intent", "task_brief", "answer_format", "risks")}
            sys = ("你是本地 Qwen4 执行代理。管理员 DSF 已完成需求理解与任务分配，"
                   "你只执行主体任务，不重新调度。\n管理员任务书：" +
                   json.dumps(brief, ensure_ascii=False)[:5000])
            wb = dict(body)
            wb["model"] = wad.get("model")
            wb["stream"] = True
            wb["stream_options"] = {"include_usage": True}
            wb["messages"] = [{"role": "system", "content": sys}] + list(body.get("messages") or [])
            wb["x_qwen4api"] = {**(body.get("x_qwen4api") or {}), "compress": "auto"}
            if estimate_messages_tokens(wb["messages"]) > 110000:
                wb["messages"] = _split_large_messages(wb["messages"])
            wb.setdefault("max_tokens", int(wad.get("default_max_tokens") or 2048))
            cli = httpx.AsyncClient(timeout=httpx.Timeout(float(wad.get("timeout_s", 900)), connect=10))
            req = cli.build_request("POST", wad["base_url"].rstrip("/") + "/chat/completions",
                                    json=wb, headers=upstream_headers(wad))
            send_task = asyncio.create_task(cli.send(req, stream=True))
            async for done in _heartbeat_wait(send_task):
                if not done:
                    yield ": keep-alive\n\n"
            r = await send_task
            if r.status_code != 200:
                await upstream_error(r)
            async for line in _iter_lines_with_heartbeat(r.aiter_lines()):
                if line is None:
                    yield ": keep-alive\n\n"
                    continue
                if line.startswith("data: ") and line.strip() != "data: [DONE]":
                    try:
                        o = json.loads(line[6:].strip())
                        u = o.get("usage") or {}
                        if u:
                            pt += int(u.get("prompt_tokens") or 0)
                            ct += int(u.get("completion_tokens") or 0)
                    except Exception:
                        pass
                if line.startswith("data: [DONE]"):
                    continue
                if not _sse_client_frame(line):
                    continue
                yield line + "\n"
        except httpx.TimeoutException as e:
            # 结构化超时帧：客户端不应只看到 terminated/裸 backend_unavailable。
            err = {"error": {"message": f"auto chain timeout at {phase}: {type(e).__name__}",
                             "type": "upstream_timeout", "code": "auto_timeout",
                             "request_id": rid, "phase": phase}}
            yield "data: " + json.dumps(err, ensure_ascii=False) + "\n\n"
        except Exception as e:
            err = {"error": {"message": f"auto stream failed at {phase}: {type(e).__name__}: {e}",
                             "type": "server_error", "code": "backend_unavailable",
                             "request_id": rid, "phase": phase}}
            yield "data: " + json.dumps(err, ensure_ascii=False) + "\n\n"
        finally:
            for t in (plan_task, send_task):
                if t is not None and not t.done():
                    t.cancel()
            try:
                if r is not None:
                    await r.aclose()
                if cli is not None:
                    await cli.aclose()
            except Exception:
                pass
            cost = cost_of(ad, pt, ct)
            QUOTA.settle(key["id"], reserved, cost)
            log_usage({"ts": time.strftime("%F %T"), "rid": rid, "key_id": key["id"],
                       "model": "auto", "adapter": "auto", "stream": True,
                       "prompt_tokens": pt, "completion_tokens": ct,
                       "cost_yuan": round(cost, 6),
                       "ms": int((now() - t0) * 1000), "status": 200})
            yield "data: [DONE]\n\n"

    return StreamingResponse(gen(), media_type="text/event-stream",
                             headers={"X-Request-Id": rid, "X-Model": "auto",
                                      "X-Adapter": "auto", "X-Auto-Plan": "1"})

async def do_stream(cfg, key, body, adapter_name, ad, rid):
    if adapter_name == "auto":
        return await auto_stream(cfg, key, body, ad, rid)
    url = ad["base_url"].rstrip("/") + "/chat/completions"
    body = dict(body)
    body["model"] = ad.get("model")
    body["stream"] = True
    timeout = httpx.Timeout(connect=10, read=float(ad.get("timeout_s", 180)),
                            write=30, pool=10)
    pt_est = estimate_messages_tokens(body["messages"])
    ct_max = int(body.get("max_tokens") or ad.get("default_max_tokens") or 1024)
    reserved = QUOTA.check_and_reserve(key, cost_of(ad, pt_est, ct_max))
    t0 = now()
    cli = httpx.AsyncClient(timeout=timeout)
    try:
        req = cli.build_request("POST", url, json=body, headers=upstream_headers(ad))
        r = await cli.send(req, stream=True)
        if r.status_code != 200:
            await upstream_error(r)
            await r.aclose()
    except OAIError:
        QUOTA.settle(key["id"], reserved, 0.0)
        await cli.aclose()
        raise
    except httpx.TimeoutException:
        QUOTA.settle(key["id"], reserved, 0.0)
        await cli.aclose()
        raise OAIError(504, "upstream_timeout", "upstream timed out", "server_error")
    except Exception as e:
        QUOTA.settle(key["id"], reserved, 0.0)
        await cli.aclose()
        raise OAIError(503, "backend_unavailable", f"upstream unavailable: {type(e).__name__}",
                       "server_error")

    async def gen():
        buf = []
        pt, ct, reasoning = pt_est, 0, 0
        got_usage = False
        try:
            async for line in r.aiter_lines():
                if line is None:
                    continue
                if line.startswith("data:"):
                    payload = line[5:].strip()
                    if payload == "[DONE]":
                        # 收到首个 [DONE] 即收口，丢弃 qwen4api 末尾统计帧与重复 [DONE]。
                        yield "data: [DONE]\n\n"
                        break
                    if payload:
                        try:
                            o = json.loads(payload)
                            u = o.get("usage") or {}
                            if u:
                                got_usage = True
                                pt = int(u.get("prompt_tokens") or pt)
                                ct = int(u.get("completion_tokens") or ct)
                                reasoning = int((u.get("completion_tokens_details") or {})
                                                .get("reasoning_tokens") or reasoning)
                            delta = ((o.get("choices") or [{}])[0].get("delta") or {})
                            if delta.get("content"):
                                buf.append(delta["content"])
                        except Exception:
                            pass
                    if not _sse_client_frame(line):
                        continue
                yield line + "\n"
        except Exception as e:
            log_event("stream_error", rid=rid, error=type(e).__name__)
            yield "data: " + json.dumps(
                {"error": {"message": "upstream stream interrupted", "type": "server_error",
                           "code": "backend_unavailable", "request_id": rid}},
                ensure_ascii=False) + "\n\n"
            yield "data: [DONE]\n\n"
        finally:
            try:
                await r.aclose()
            except Exception:
                pass
            try:
                await cli.aclose()
            except Exception:
                pass
            if not ct:
                ct = estimate_tokens("".join(buf))
            cost = cost_of(ad, pt, ct)
            QUOTA.settle(key["id"], reserved, cost)
            log_usage({"ts": time.strftime("%F %T"), "rid": rid, "key_id": key["id"],
                       "model": body["model"], "adapter": adapter_name, "stream": True,
                       "prompt_tokens": pt, "completion_tokens": ct,
                       "reasoning_tokens": reasoning, "cached_tokens": 0,
                       "cost_yuan": round(cost, 6), "ms": int((now() - t0) * 1000),
                       "status": 200, "usage_estimated": not got_usage})

    headers = {"X-Request-Id": rid, "X-Model": str(body["model"]),
               "X-Adapter": adapter_name, "Cache-Control": "no-cache"}
    return StreamingResponse(gen(), media_type="text/event-stream", headers=headers)


@app.post("/v1/chat/completions")
async def chat_completions(request: Request):
    rid = request.state.rid
    key = pick_key(request)
    raw = await request.body()
    # 8MB：1M tokens 纯中文约 3MB（UTF-8 3B/字），2MB 会先于 1M 契约触发 request_too_large。
    if len(raw) > 8 * 1024 * 1024:
        _record_413(rid, "request_too_large", model="<unparsed>", adapter="<unparsed>", body_bytes=len(raw), action="reject")
        raise OAIError(413, "request_too_large", "request body exceeds 8MB", param="body")
    body = parse_body(raw)
    cfg = config()
    name, adapter_name, ad = route_model(cfg, key, body.get("model"))
    max_tokens = int(body.get("max_tokens") or ad.get("default_max_tokens") or 1024)
    pt_est = estimate_messages_tokens(body["messages"])
    max_context = int(ad.get("max_context", 131072))
    if pt_est + max_tokens > max_context:
        # 本地分支：把超限请求交给 qwen4api 的 compress:auto，而不是在门口 413。
        # qwen4api 仍以 128K 为物理档，压缩后返回；超过 1M 的极端体才拒绝。
        if adapter_name in ("qwen4", "auto") and pt_est <= 1048576:
            xc = body.get("x_qwen4api") if isinstance(body.get("x_qwen4api"), dict) else {}
            xc["compress"] = "auto"
            body["x_qwen4api"] = xc
            body["messages"] = _split_large_messages(body.get("messages") or [])
            log_event("compress_forward", rid=rid, model=name, adapter=adapter_name,
                      pt_est=pt_est, max_tokens=max_tokens, max_context=max_context,
                      messages_after=len(body["messages"]))
        else:
            _record_413(rid, "context_too_large", model=name, adapter=adapter_name,
                        pt_est=pt_est, max_tokens=max_tokens, max_context=max_context,
                        action="reject")
            raise OAIError(413, "context_too_large",
                           f"estimated context {pt_est + max_tokens} exceeds "
                           f"{max_context}", param="messages")
    try:
        if body.get("stream"):
            return await do_stream(cfg, key, body, adapter_name, ad, rid)
        return await do_nonstream(cfg, key, body, adapter_name, ad, rid)
    except OAIError as e:
        # P0 fallback: DSF failure -> Qwen (only if key allows qwen4)
        if adapter_name == "dsf" and cfg.get("fallback_to_qwen") and e.status in (503, 504):
            qad = (cfg.get("adapters") or {}).get("qwen4")
            allowed = key.get("models") or []
            if qad and (not allowed or "qwen4" in allowed):
                request.state.fallback_to = "qwen4"
                log_event("fallback", rid=rid, frm="dsf", to="qwen4", reason=e.code)
                body2 = dict(body)
                body2["model"] = "qwen4-35b-a3b-ud-iq4_xs"
                if body2.get("stream"):
                    return await do_stream(cfg, key, body2, "qwen4", qad, rid)
                return await do_nonstream(cfg, key, body2, "qwen4", qad, rid)
        raise


@app.get("/v1/admin/keys")
async def admin_keys(request: Request):
    ak = request.headers.get("x-admin-key", "")
    try:
        real = ADMIN_F.read_text(encoding="utf-8").strip()
    except Exception:
        real = ""
    if request.client and request.client.host not in ("127.0.0.1", "::1"):
        raise OAIError(403, "insufficient_scope", "admin endpoint is local-only",
                       "permission_error")
    if not ak or not real or not hmac.compare_digest(ak, real):
        raise OAIError(403, "insufficient_scope", "admin key required",
                       "permission_error")
    return {"object": "list",
            "data": [{k: v for k, v in e.items() if k != "sha"}
                     for e in load_json(KEYS_F, [])]}


# ------------------------------------------------------------------ CLI
def cmd_key(args):
    keys = load_json(KEYS_F, [])
    if args.action == "add":
        raw = "q4o-" + secrets.token_hex(20)
        models = [x.strip() for x in (args.models or "dsf,qwen4").split(",") if x.strip()]
        name = args.target or args.name
        lim = (config().get("limits") or {})
        rpm = args.rpm if args.rpm is not None else int(lim.get("default_rpm", 60))
        daily = args.daily if args.daily is not None else int(lim.get("default_daily", 1000))
        cost = args.cost if args.cost is not None else float(lim.get("default_max_cost_yuan", 5.0))
        ent = {"id": "k_" + uuid.uuid4().hex[:8], "name": name, "sha": sha(raw),
               "enabled": True, "models": models, "rpm": rpm,
               "daily": daily, "max_cost_yuan": cost,
               "created": time.strftime("%F %T"), "note": args.note or ""}
        keys.append(ent)
        save_json(KEYS_F, keys)
        print(json.dumps({"id": ent["id"], "name": ent["name"], "key": raw,
                          "models": models, "rpm": rpm, "daily": daily,
                          "max_cost_yuan": cost}, ensure_ascii=False, indent=1))
        print("!! 明文 key 只显示这一次，请立即保存 !!", file=sys.stderr)
    elif args.action == "list":
        out = [{k: e.get(k) for k in ("id", "name", "enabled", "models", "rpm",
                                      "daily", "max_cost_yuan", "created", "note")}
               for e in keys]
        print(json.dumps(out, ensure_ascii=False, indent=1))
    elif args.action == "revoke":
        hit = False
        for e in keys:
            if e.get("id") == args.target or e.get("name") == args.target:
                e["enabled"] = False
                hit = True
        save_json(KEYS_F, keys)
        print("revoked" if hit else "not found")
    else:
        print("action: add|list|revoke")
        return 2
    return 0


def main():
    ensure_files()
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("serve")
    s.add_argument("--port", type=int, default=18807)
    s.add_argument("--host", default="0.0.0.0")
    k = sub.add_parser("key")
    k.add_argument("action", choices=["add", "list", "revoke"])
    k.add_argument("target", nargs="?")
    k.add_argument("--name", default="default")
    k.add_argument("--models", default="dsf,qwen4")
    k.add_argument("--rpm", type=int, default=None)
    k.add_argument("--daily", type=int, default=None)
    k.add_argument("--cost", type=float, default=None)
    k.add_argument("--note", default="")
    a = ap.parse_args()
    if a.cmd == "key":
        return cmd_key(a)
    uvicorn.run(app, host=a.host, port=a.port, log_level="warning")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
