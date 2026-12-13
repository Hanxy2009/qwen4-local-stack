# -*- coding: utf-8 -*-
"""p0_smoke.py - self-contained P0 frontdoor acceptance tests.

Creates its own keys via the local CLI, runs the auth/streaming/quota matrix,
and revokes them at the end. Requires the service on :18807.
"""
import json
import os
import subprocess
import sys
import threading
import time

import requests

BASE = "http://127.0.0.1:18807"
PORTAL = "http://127.0.0.1:8097"
HERE = os.path.dirname(os.path.abspath(__file__))
PY = sys.executable
SKIP_QWEN = "--no-qwen" in sys.argv


def cli(*args, timeout=30):
    r = subprocess.run([PY, os.path.join(HERE, "frontdoor.py"), *args],
                       cwd=HERE, capture_output=True, text=True,
                       encoding="utf-8", errors="replace", timeout=timeout)
    if r.returncode != 0:
        raise RuntimeError(f"cli failed: {args} {r.stderr[-300:]}")
    return r.stdout


def add_key(name, models="dsf,qwen4", rpm=60, daily=100, cost=5.0):
    out = cli("key", "add", name, "--models", models, "--rpm", str(rpm),
              "--daily", str(daily), "--cost", str(cost))
    return json.loads(out)


def revoke(name):
    try:
        cli("key", "revoke", name)
    except Exception:
        pass


def jpost(path, key, body, stream=False, timeout=180):
    h = {"Content-Type": "application/json"}
    if key:
        h["Authorization"] = "Bearer " + key
    return requests.post(BASE + path, headers=h, json=body, stream=stream, timeout=timeout)


def check(name, cond, detail=""):
    print(("PASS " if cond else "FAIL ") + name + (" | " + str(detail)[:180] if detail else ""))
    return bool(cond)


def wait_up(timeout=20):
    for _ in range(timeout):
        try:
            r = requests.get(BASE + "/health", timeout=2)
            if r.status_code == 200:
                return True
        except Exception:
            pass
        time.sleep(1)
    return False


def set_pricing(inp, out, timeout=5):
    p = os.path.join(HERE, "frontdoor_config.json")
    c = json.load(open(p, encoding="utf-8"))
    old = c["adapters"]["dsf"].get("pricing")
    c["adapters"]["dsf"]["pricing"] = {"in_per_m": inp, "out_per_m": out}
    json.dump(c, open(p, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    return old


def main():
    if not wait_up():
        raise SystemExit("frontdoor not up on 18807")
    names = ["t_smoke", "t_qwenonly", "t_rpm1", "t_cost", "t_conc", "t_revoke", "t_daily1", "t_fallback"]
    for n in names:
        revoke(n)
    ok = True
    smoke = add_key("t_smoke", "dsf,qwen4", 60, 100)
    qwenonly = add_key("t_qwenonly", "qwen4", 60, 100)
    rpm1 = add_key("t_rpm1", "dsf", 1, 100)
    revokekey = add_key("t_revoke", "dsf", 60, 100)

    r = requests.get(BASE + "/health", timeout=10)
    ok &= check("health 200", r.status_code == 200 and r.json().get("ok"), r.text[:120])
    _ad = r.json().get("adapters", {})
    ok &= check("health dsf up", _ad.get("dsf", {}).get("up"))
    if not SKIP_QWEN:
        ok &= check("health qwen4 up", _ad.get("qwen4", {}).get("up"))
    else:
        print("SKIP health qwen4 (--no-qwen)")

    r = requests.get(BASE + "/v1/models", timeout=10)
    ok &= check("missing key 401", r.status_code == 401, r.text[:120])
    ok &= check("missing key code", (r.json().get("error") or {}).get("code") == "missing_api_key")

    r = requests.get(BASE + "/v1/models", headers={"Authorization": "Bearer q4o-bad"}, timeout=10)
    ok &= check("bad key 401", r.status_code == 401, r.text[:120])
    ok &= check("bad key code", (r.json().get("error") or {}).get("code") == "invalid_api_key")

    r = requests.get(BASE + "/v1/models", headers={"Authorization": "Bearer " + smoke["key"]}, timeout=10)
    ok &= check("models 200", r.status_code == 200 and len(r.json().get("data", [])) >= 2, r.text[:140])

    r = jpost("/v1/chat/completions", qwenonly["key"],
              {"model": "dsf", "messages": [{"role": "user", "content": "hi"}], "max_tokens": 8})
    ok &= check("model not allowed 403", r.status_code == 403, r.text[:140])

    big = {"model": "dsf", "messages": [{"role": "user", "content": "汉" * 300000}], "max_tokens": 16}
    r = jpost("/v1/chat/completions", smoke["key"], big)
    ok &= check("context too large 413", r.status_code == 413, r.text[:140])

    r = jpost("/v1/chat/completions", smoke["key"],
              {"model": "dsf", "messages": [{"role": "user", "content": "只回复：OK"}],
               "max_tokens": 256, "temperature": 0})
    good = r.status_code == 200 and r.json().get("choices")
    ok &= check("dsf non-stream 200", good, r.text[:180])
    ok &= check("dsf request id header", bool(r.headers.get("X-Request-Id")), dict(r.headers))
    if good:
        u = r.json().get("usage") or {}
        ok &= check("dsf usage tokens", (u.get("total_tokens") or 0) > 0, u)

    r = jpost("/v1/chat/completions", smoke["key"],
              {"model": "dsf", "messages": [{"role": "user", "content": "数到三"}],
               "max_tokens": 128, "stream": True}, stream=True)
    ok &= check("dsf stream 200", r.status_code == 200 and "text/event-stream" in r.headers.get("content-type", ""))
    lines = []
    try:
        for line in r.iter_lines(decode_unicode=True):
            if line:
                lines.append(line)
            if len(lines) > 200:
                break
    finally:
        r.close()
    ok &= check("dsf stream has data", any(x.startswith("data: ") for x in lines), len(lines))
    ok &= check("dsf stream done", any("[DONE]" in x for x in lines), lines[-3:])

    b = {"model": "dsf", "messages": [{"role": "user", "content": "OK"}], "max_tokens": 16}
    r1 = jpost("/v1/chat/completions", rpm1["key"], b)
    r2 = jpost("/v1/chat/completions", rpm1["key"], b)
    ok &= check("rpm first 200", r1.status_code == 200, r1.status_code)
    ok &= check("rpm second 429", r2.status_code == 429, r2.text[:140])
    ok &= check("rpm retry-after", bool(r2.headers.get("Retry-After")), dict(r2.headers))

    daily1 = add_key("t_daily1", "dsf", 60, 1)
    d1 = jpost("/v1/chat/completions", daily1["key"], b)
    d2 = jpost("/v1/chat/completions", daily1["key"], b)
    ok &= check("daily first 200", d1.status_code == 200, d1.status_code)
    ok &= check("daily second 429", d2.status_code == 429, d2.text[:140])
    ok &= check("daily retry-after", bool(d2.headers.get("Retry-After")), dict(d2.headers))

    # cost reservation: tiny cap -> 429 before upstream
    old = set_pricing(1.0, 4.0)
    try:
        costkey = add_key("t_cost", "dsf", 60, 100, 0.000001)
        r = jpost("/v1/chat/completions", costkey["key"],
                  {"model": "dsf", "messages": [{"role": "user", "content": "OK"}], "max_tokens": 64})
        ok &= check("cost quota 429", r.status_code == 429, r.text[:140])
        ok &= check("cost retry-after", bool(r.headers.get("Retry-After")), dict(r.headers))
    finally:
        set_pricing(old.get("in_per_m", 0.0), old.get("out_per_m", 0.0))

    # concurrent reservation: cap fits one request, two threads -> one 200 one 429
    old = set_pricing(1.0, 4.0)
    try:
        conckey = add_key("t_conc", "dsf", 60, 100, 0.0005)
        body = {"model": "dsf", "messages": [{"role": "user", "content": "OK"}], "max_tokens": 64}
        res = []

        def go():
            rr = jpost("/v1/chat/completions", conckey["key"], body, timeout=60)
            res.append(rr.status_code)

        ts = [threading.Thread(target=go) for _ in range(2)]
        [t.start() for t in ts]
        [t.join() for t in ts]
        ok &= check("concurrent reservation one 429", sorted(res) == [200, 429], res)
    finally:
        set_pricing(old.get("in_per_m", 0.0), old.get("out_per_m", 0.0))

    # revoke
    revoke("t_revoke")
    r = requests.get(BASE + "/v1/models", headers={"Authorization": "Bearer " + revokekey["key"]}, timeout=10)
    ok &= check("revoked 401", r.status_code == 401, r.text[:140])

    # admin endpoint
    try:
        admin = open(os.path.join(HERE, "frontdoor_admin.key"), encoding="utf-8").read().strip()
        ra = requests.get(BASE + "/v1/admin/keys", headers={"X-Admin-Key": admin}, timeout=10)
        rb = requests.get(BASE + "/v1/admin/keys", timeout=10)
        ok &= check("admin keys 200", ra.status_code == 200 and isinstance(ra.json().get("data"), list), ra.text[:140])
        ok &= check("admin no key 403", rb.status_code == 403, rb.text[:140])
    except Exception as e:
        ok &= check("admin endpoint", False, repr(e))

    # P1-6 新增：403 响应不得 chunked；portal 120K qwen4；portal auto tool_calls
    try:
        r403 = requests.post(PORTAL + "/v1/admin/keys", timeout=10)
        ok &= check("portal 403 no chunked",
                    r403.status_code == 403
                    and "Transfer-Encoding" not in r403.headers
                    and bool(r403.headers.get("Content-Length")),
                    dict(r403.headers))
    except Exception as e:
        ok &= check("portal 403 no chunked", False, repr(e))

    if not SKIP_QWEN:
        # 120K token prompt 必须 200（压缩后）或带 code/param 的 413，不得裸 413
        big120 = "汉" * 120000
        try:
            r120 = requests.post(PORTAL + "/v1/chat/completions",
                                 headers={"Authorization": "Bearer " + smoke["key"],
                                          "Content-Type": "application/json"},
                                 json={"model": "qwen4",
                                       "messages": [{"role": "user", "content": big120}],
                                       "max_tokens": 16384}, timeout=600)
            ok &= check("portal qwen4 120K 200/413", r120.status_code in (200, 413),
                        {"status": r120.status_code, "body": r120.text[:180]})
            if r120.status_code == 200:
                ok &= check("portal qwen4 120K context meta",
                            bool((r120.json().get("qwen4api") or {}).get("context")),
                            str((r120.json().get("qwen4api") or {}).get("context"))[:180])
            else:
                e = (r120.json().get("error") or {})
                ok &= check("portal qwen4 120K 413 code/param",
                            bool(e.get("code")) and bool(e.get("param")), e)
        except Exception as e:
            ok &= check("portal qwen4 120K 200/413", False, repr(e))

        tools = [{"type": "function", "function": {
            "name": "read_file", "description": "Read a text file",
            "parameters": {"type": "object", "properties": {"path": {"type": "string"}},
                           "required": ["path"]}}}]
        try:
            rt = requests.post(PORTAL + "/v1/chat/completions",
                               headers={"Authorization": "Bearer " + smoke["key"],
                                        "Content-Type": "application/json"},
                               json={"model": "auto",
                                     "messages": [{"role": "user",
                                                   "content": "读取 C:/tmp/demo.txt，必须调用工具。"}],
                                     "max_tokens": 256, "tools": tools,
                                     "tool_choice": "auto"}, timeout=600)
            tc = ((rt.json().get("choices") or [{}])[0].get("message") or {}).get("tool_calls")
            ok &= check("portal auto tool_calls", rt.status_code == 200 and bool(tc),
                        {"status": rt.status_code, "tool_calls": tc, "body": rt.text[:180]})
        except Exception as e:
            ok &= check("portal auto tool_calls", False, repr(e))

        # 流式必须只发 OpenAI 帧：qwen4api 统计帧会被 ZCode Zod 判为非法 chunk。
        try:
            with requests.post(PORTAL + "/v1/chat/completions",
                               headers={"Authorization": "Bearer " + smoke["key"],
                                        "Content-Type": "application/json"},
                               json={"model": "auto",
                                     "messages": [{"role": "user", "content": "Reply only: OK"}],
                                     "max_tokens": 512, "stream": True},
                               stream=True, timeout=600) as rs:
                raw = [ln.decode("utf-8", "replace") for ln in rs.iter_lines()]
            lines = [x for x in raw if x.startswith("data:")]
            payload = "\n".join(lines)
            ok &= check("portal auto stream openai frames",
                        rs.status_code == 200
                        and "text/event-stream" in rs.headers.get("Content-Type", "")
                        and any('"choices"' in x for x in lines if x != "data: [DONE]")
                        and "qwen4api" not in payload
                        and lines and lines[-1] == "data: [DONE]",
                        {"status": rs.status_code, "frames": len(lines),
                         "last": lines[-1] if lines else ""})
            hb = [x for x in raw if x.strip() == ": keep-alive"]
            ok &= check("portal auto stream heartbeat",
                        rs.status_code == 200 and len(hb) >= 2
                        and next((x for x in raw if x.strip()), "") == ": keep-alive",
                        {"heartbeats": len(hb), "first": next((x for x in raw if x.strip()), "")})
        except Exception as e:
            ok &= check("portal auto stream openai frames", False, repr(e))

    # --no-qwen：跳过 fallback/Qwen 路由，避免和双车道生产抢 2 个推理槽
    if SKIP_QWEN:
        r = requests.get(BASE + "/v1/usage", headers={"Authorization": "Bearer " + smoke["key"]}, timeout=20)
        ok &= check("usage 200", r.status_code == 200 and r.json().get("requests", 0) >= 2, r.text[:180])
        for n in names:
            revoke(n)
        print("RESULT", "PASS" if ok else "FAIL")
        return 0 if ok else 1

    # fallback: break dsf base_url, expect qwen4 answer with X-Adapter
    cfgp = os.path.join(HERE, "frontdoor_config.json")
    cfg = json.load(open(cfgp, encoding="utf-8"))
    old_url = cfg["adapters"]["dsf"]["base_url"]
    cfg["adapters"]["dsf"]["base_url"] = "http://127.0.0.1:9/v1"
    json.dump(cfg, open(cfgp, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    try:
        fbkey = add_key("t_fallback", "dsf,qwen4", 60, 100)
        rf = jpost("/v1/chat/completions", fbkey["key"],
                   {"model": "dsf", "messages": [{"role": "user", "content": "只回复：OK"}],
                    "max_tokens": 64}, timeout=600)
        ok &= check("fallback dsf->qwen4 200", rf.status_code == 200 and rf.headers.get("X-Adapter") == "qwen4",
                    {"status": rf.status_code, "adapter": rf.headers.get("X-Adapter")})
    finally:
        cfg["adapters"]["dsf"]["base_url"] = old_url
        json.dump(cfg, open(cfgp, "w", encoding="utf-8"), ensure_ascii=False, indent=1)

    # qwen route (thinking model; allow long queue)
    r = jpost("/v1/chat/completions", smoke["key"],
              {"model": "qwen4", "messages": [{"role": "user", "content": "只回复：OK"}],
               "max_tokens": 64}, timeout=600)
    ok &= check("qwen4 200", r.status_code == 200 and r.json().get("choices"), r.text[:180])

    r = requests.get(BASE + "/v1/usage", headers={"Authorization": "Bearer " + smoke["key"]}, timeout=20)
    ok &= check("usage 200", r.status_code == 200 and r.json().get("requests", 0) >= 2, r.text[:180])

    for n in names:
        revoke(n)
    print("RESULT", "PASS" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as e:
        print("ERROR", repr(e))
        raise SystemExit(2)
