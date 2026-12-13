# -*- coding: utf-8 -*-
"""qwen_hourly_ops.py — Qwen4 每小时间值班：读 perf/队列/API，DSF 诊断，写管理台

调度：Qwen_HourlyOps 每小时 :10（WP_HourlyPerf 在 :05 采集数据）。
职责：单一“分析层”，复用 hourly_perf 的指标与告警；只做 last-resort keeper 触发，
不重复 hourly_perf/watch 的 self-heal，不自动起 P1 服务。
安全：不改 parallel/ram-experts/context，不重启 MSI/<phone>，不杀用户进程。
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import time
from datetime import datetime, timedelta
from pathlib import Path

import httpx

import qwen_admin_ops as ops

try:
    import qwen_tools
except Exception:
    qwen_tools = None

BASE = Path(r"C:\Users\WU\bin\qwen4api")
P1_DIR = Path(r"C:\Users\WU\.zcode\workspace\draft-bd9d7efd-f74a-49e9-bb66-c9098594fb23\llm_bench_20261206")
LOG = Path(r"C:\Users\WU\bin\logs\qwen_hourly_ops.log")
CASE_LOG = BASE / "maintenance_cases.jsonl"
RUNNER_LOG = P1_DIR / "runner_dual_wu.log"
NO_WIN = 0x08000000
SKILLS_DEFAULT = ["qwen4api-gateway", "qwen4-maintenance-playbook"]
# 已知、待人工分诊的隔离卡：只提示一次，不每小时重复升级
KNOWN_QUARANTINE = {"B2-B086_flask-api-development"}


def log(s: str) -> None:
    LOG.parent.mkdir(parents=True, exist_ok=True)
    with open(LOG, "a", encoding="utf-8") as f:
        f.write(f"[{time.strftime('%F %T')}] {s}\n")


def status_json() -> dict:
    try:
        key = (BASE / "admin.key").read_text(encoding="ascii").strip()
        r = httpx.get("http://127.0.0.1:18805/system/status",
                      headers={"Authorization": "Bearer " + key}, timeout=12)
        return r.json() if r.status_code == 200 else {"error": r.status_code}
    except Exception as e:
        return {"error": f"{type(e).__name__}: {e}"}


def p1_stats() -> dict:
    if not ops.P1_DB.exists():
        return {"error": "p1 db missing"}
    con = ops._conn(ops.P1_DB)
    try:
        has = ops._p1_has_project(con)
        since = (datetime.now() - timedelta(hours=1)).strftime("%F %T")
        cols = "project" if has else "NULL AS project"
        rows = con.execute(
            f"SELECT {cols},status,COUNT(*) n FROM requests WHERE created_at>=? "
            "AND status IN ('queued','running','verifying') "
            "GROUP BY project,status", (since,)).fetchall()
        out = {}
        for r in rows:
            p = r["project"] or "unclassified"
            out.setdefault(p, {})[r["status"]] = r["n"]
        recent = con.execute(
            "SELECT id,status,created_at,finished_at FROM requests "
            "ORDER BY id DESC LIMIT 5").fetchall()
        active = con.execute(
            "SELECT id,project,status,created_at,started_at FROM requests "
            "WHERE status IN ('running','verifying') ORDER BY created_at").fetchall() \
            if has else con.execute(
            "SELECT id,NULL AS project,status,created_at,started_at FROM requests "
            "WHERE status IN ('running','verifying') ORDER BY created_at").fetchall()
        now_dt = datetime.now()
        stuck = []
        for r in active:
            st = ops._parse_ts(r["started_at"] or r["created_at"] or "")
            if st and (now_dt - st).total_seconds() > 45 * 60:
                stuck.append({"id": r["id"], "project": r["project"] or "unclassified",
                              "status": r["status"], "age_min": round((now_dt-st).total_seconds()/60, 1)})
        failed = [dict(x) for x in con.execute(
            "SELECT id,project,status,error,created_at,finished_at FROM requests "
            "WHERE status='failed' AND finished_at>=? ORDER BY id DESC LIMIT 5",
            (since,)).fetchall()] if has else []
        return {"active_last_hour": out,
                "active": [dict(x) for x in active],
                "stuck_over_45min": stuck,
                "recent_failed": failed,
                "note": "P1 test/non-production; only active queued/running needs attention",
                "recent": [dict(x) for x in recent]}
    except Exception as e:
        return {"error": f"{type(e).__name__}: {e}"}
    finally:
        con.close()


def runner_stats() -> dict:
    """Real production queue from the runner log (feed queue is stale)."""
    try:
        lines = RUNNER_LOG.read_text(encoding="utf-8", errors="replace").splitlines()[-800:]
    except Exception as e:
        return {"error": f"{type(e).__name__}: {e}"}
    q = quar = last = None
    for ln in lines:
        m = re.search(r"dual batch queue=(\d+)\s+quarantined=(\d+)", ln)
        if m:
            q, quar = int(m.group(1)), int(m.group(2))
        if ln.startswith("["):
            last = ln.strip()
    qcards = []
    try:
        qcards = json.loads((P1_DIR / "quarantine_cards.json").read_text(encoding="utf-8"))[:10]
        for c in qcards:
            c["known"] = c.get("id") in KNOWN_QUARANTINE
    except Exception:
        pass
    return {"queue": q, "quarantined": quar, "quarantined_cards": qcards,
            "last_card": last}


def reap_stale_p1(no_fix: bool) -> list[str]:
    """P1 running/verifying >45min 视为卡死；标记 failed，避免永久占位。"""
    if not ops.P1_DB.exists():
        return []
    con = ops._conn(ops.P1_DB, True)
    try:
        rows = con.execute(
            "SELECT id,status,started_at,created_at FROM requests "
            "WHERE status IN ('running','verifying')").fetchall()
        now_dt = datetime.now()
        out = []
        for r in rows:
            st = ops._parse_ts(r["started_at"] or r["created_at"] or "")
            if not st or (now_dt - st).total_seconds() < 45 * 60:
                continue
            age = round((now_dt - st).total_seconds() / 60, 1)
            if no_fix:
                out.append(f"stale P1 {r['id']} {age}min, would mark failed")
            else:
                con.execute(
                    "UPDATE requests SET status='failed', error=?, finished_at=? "
                    "WHERE id=? AND status IN ('running','verifying')",
                    ("stale by hourly_ops >45min", now_dt.strftime("%F %T"), r["id"]))
                con.commit()
                out.append(f"stale P1 {r['id']} {age}min -> failed")
        return out
    except Exception as e:
        return [f"stale P1 reap failed: {type(e).__name__}"]
    finally:
        con.close()


def safe_fixes(health: dict, no_fix: bool, perf: dict) -> list[str]:
    """分析层 + 安全自愈：热保护、stale job、stale P1、上游 keeper。

    不做：改引擎参数、重启 MSI/<phone>、杀用户进程。
    """
    acts = []
    acts += thermal_guard(perf, no_fix)
    acts += reap_stale_p1(no_fix)
    if qwen_tools:
        try:
            for j in (qwen_tools.job_list(30).get("jobs") or []):
                if j.get("status") != "running":
                    continue
                elapsed = float(j.get("elapsed_s") or 0)
                limit = float(j.get("timeout_s") or 600) + 300
                if elapsed > limit:
                    if no_fix:
                        acts.append(f"stale job {j.get('id')} {elapsed:.0f}s (> {limit:.0f}s), would stop")
                    else:
                        r = qwen_tools.job_stop(j.get("id"))
                        acts.append(f"stale job {j.get('id')} stopped: {r.get('status', r.get('error'))}")
        except Exception as e:
            acts.append(f"job reap failed: {type(e).__name__}")
    if no_fix:
        return acts
    perf_actions = perf.get("actions") or []
    already = any("StrataServeKeep" in str(a) for a in perf_actions)
    if not health.get("upstream_up") and not already:
        try:
            subprocess.run(
                ['ssh', '-o', 'ConnectTimeout=8', 'desktop-direct',
                 'schtasks /run /tn StrataServeKeep'],
                capture_output=True, timeout=40, creationflags=NO_WIN)
            acts.append("qwen upstream down -> StrataServeKeep triggered")
        except Exception as e:
            acts.append(f"upstream fix failed: {type(e).__name__}")
    return acts


def thermal_guard(perf: dict, no_fix: bool) -> list[str]:
    """高温 + SM 降到 1.9GHz 时启用 job 保护；连续两次正常后解除。"""
    if not qwen_tools:
        return []
    gpu = (perf or {}).get("gpu") or {}
    try:
        temp = float(gpu.get("temp_c"))
        sm = int(gpu.get("sm_mhz"))
    except Exception:
        return []
    p = qwen_tools.THERMAL_GUARD
    try:
        old = json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        old = {}
    actions = []
    hot = temp >= 78 and sm > 0 and sm < 2000
    if hot:
        until_ts = time.time() + 20 * 60
        g = {"active": True, "reason": "high_temp_downclock", "temp_c": temp,
             "sm_mhz": sm, "normal_streak": 0, "until_ts": until_ts,
             "until": datetime.fromtimestamp(until_ts).strftime("%F %T"),
             "updated_at": time.strftime("%F %T")}
        if not no_fix:
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(json.dumps(g, ensure_ascii=False, indent=1), encoding="utf-8")
        actions.append(f"thermal guard ON: {temp:.1f}C / {sm}MHz; long job_start blocked 20min")
    elif old.get("active"):
        streak = int(old.get("normal_streak") or 0)
        streak = streak + 1 if (temp <= 77 and sm >= 2000) else 0
        if streak >= 2:
            if not no_fix:
                p.unlink(missing_ok=True)
            actions.append(f"thermal guard OFF: {temp:.1f}C / {sm}MHz stable")
        elif not no_fix:
            old["normal_streak"] = streak
            old["updated_at"] = time.strftime("%F %T")
            p.write_text(json.dumps(old, ensure_ascii=False, indent=1), encoding="utf-8")
    return actions


def history_7d(days: int = 7) -> dict:
    """近 7 天趋势：perf、维护历史、P1 状态/失败、job 结果。"""
    cutoff = datetime.now() - timedelta(days=int(days))
    perf_rows = []
    for f in sorted((BASE.parent / "logs").glob("hourly_perf_*.json")):
        try:
            d = json.loads(f.read_text(encoding="utf-8"))
            ts = datetime.strptime(d.get("ts", ""), "%Y-%m-%d %H:%M:%S")
        except Exception:
            continue
        if ts >= cutoff:
            g = d.get("gpu") or {}
            live = d.get("live") or {}
            perf_rows.append({"ts": d.get("ts"), "power": g.get("power_w"),
                              "temp": g.get("temp_c"), "sm": g.get("sm_mhz"),
                              "util": g.get("util"), "tok_s": live.get("tok_s")})
    powers = [x["power"] for x in perf_rows if isinstance(x["power"], (int, float))]
    temps = [x["temp"] for x in perf_rows if isinstance(x["temp"], (int, float))]
    sms = [x["sm"] for x in perf_rows if isinstance(x["sm"], (int, float))]
    toks = [x["tok_s"] for x in perf_rows if isinstance(x["tok_s"], (int, float))]
    perf = {
        "samples": len(perf_rows),
        "power_avg": round(sum(powers) / len(powers), 1) if powers else None,
        "temp_max": max(temps) if temps else None,
        "temp_avg": round(sum(temps) / len(temps), 1) if temps else None,
        "sm_min": min(sms) if sms else None,
        "downclock_samples": sum(1 for x in sms if x and x < 2000),
        "hot_samples": sum(1 for x in temps if x and x >= 78),
        "decode_avg": round(sum(toks) / len(toks), 1) if toks else None,
    }
    maint = []
    try:
        con = ops._conn(ops.ADMIN_DB)
        rows = con.execute(
            "SELECT id,title,actions_json,skills_json,created_at FROM maintenance_reports "
            "WHERE created_at>=? ORDER BY id DESC LIMIT 100",
            (cutoff.strftime("%F %T"),)).fetchall()
        con.close()
        for r in rows:
            maint.append({"id": r["id"], "title": r["title"], "created_at": r["created_at"],
                          "actions": r["actions_json"] or "[]", "skills": r["skills_json"] or "[]"})
    except Exception:
        pass
    p1 = {}
    try:
        con = ops._conn(ops.P1_DB)
        for r in con.execute(
                "SELECT status,COUNT(*) n FROM requests WHERE created_at>=? GROUP BY status",
                (cutoff.strftime("%F %T"),)):
            p1[r["status"]] = r["n"]
        fails = {}
        for r in con.execute(
                "SELECT error,COUNT(*) n FROM requests WHERE status='failed' AND finished_at>=? "
                "GROUP BY error ORDER BY n DESC LIMIT 8",
                (cutoff.strftime("%F %T"),)):
            fails[(r["error"] or "unknown")[:160]] = r["n"]
        p1["failed_patterns"] = fails
        con.close()
    except Exception:
        pass
    jobs = qwen_tools.job_history(days) if qwen_tools else {}
    return {"days": int(days), "perf": perf, "maintenance": maint,
            "p1": p1, "jobs": jobs}


def mark_p1_failed(req_id: str, reason: str = "stale by hourly_ops >45min") -> bool:
    try:
        con = ops._conn(ops.P1_DB, True)
        con.execute(
            "UPDATE requests SET status='failed', error=?, finished_at=? "
            "WHERE id=? AND status IN ('running','verifying')",
            (reason, datetime.now().strftime("%F %T"), req_id))
        con.commit()
        con.close()
        return True
    except Exception:
        return False


def current_candidates(health: dict, perf: dict, p1: dict) -> list[dict]:
    """当前可执行候选；只给 DSF 选择，不预执行。"""
    gpu = (perf or {}).get("gpu") or {}
    temp = gpu.get("temp_c")
    sm = gpu.get("sm_mhz")
    out = [{"id": "observe", "type": "observe", "reason": "只记录，不动作"}]
    if isinstance(temp, (int, float)) and isinstance(sm, (int, float)) and temp >= 78 and 0 < sm < 2000:
        out.append({"id": "thermal_on", "type": "thermal_guard_on",
                    "temp": temp, "sm": sm,
                    "reason": f"{temp}C/{sm}MHz 高温降频，阻止新长 job"})
    guard = qwen_tools.thermal_guard() if qwen_tools else {}
    if guard.get("active") and isinstance(temp, (int, float)) and temp <= 77 \
            and isinstance(sm, (int, float)) and sm >= 2000:
        out.append({"id": "thermal_off", "type": "thermal_guard_off",
                    "temp": temp, "sm": sm,
                    "reason": f"{temp}C/{sm}MHz 已恢复，解除保护"})
    for j in (qwen_tools.job_list(30).get("jobs") if qwen_tools else []):
        if j.get("status") == "running" and float(j.get("elapsed_s") or 0) > float(j.get("timeout_s") or 600) + 300:
            out.append({"id": "stop_" + j["id"], "type": "stop_job", "target": j["id"],
                        "reason": f"job 超时 {j.get('elapsed_s')}s"})
    for s in (p1.get("stuck_over_45min") or []):
        out.append({"id": "stale_" + s["id"], "type": "mark_stale_p1", "target": s["id"],
                    "reason": f"{s['age_min']}min 未完成，疑似卡死"})
    if not (health or {}).get("upstream_up"):
        out.append({"id": "strata_keeper", "type": "strata_keeper",
                    "reason": "Qwen upstream down"})
    return out


def parse_decision(text: str) -> dict:
    """从 DSF Markdown 中取 ```json {actions,skills,reason}```。"""
    blocks = re.findall(r"```(?:json)?\s*([\s\S]*?)```", text or "")
    for b in reversed(blocks):
        try:
            d = json.loads(b)
            if isinstance(d, dict) and isinstance(d.get("actions"), list):
                return d
        except Exception:
            continue
    return {}


def apply_decisions(decisions: dict, candidates: list[dict], no_fix: bool) -> tuple[list, list]:
    allowed = {c["id"]: c for c in candidates}
    planned, applied = [], []
    for a in (decisions.get("actions") or [])[:4]:
        if not isinstance(a, dict):
            continue
        cid = a.get("id") or a.get("target") or a.get("type")
        c = allowed.get(cid)
        if not c:
            planned.append({"action": a, "status": "rejected-not-candidate"})
            continue
        planned.append({"action": c, "status": "planned"})
        if no_fix:
            continue
        t = c["type"]
        try:
            if t == "thermal_guard_on":
                thermal_guard({"gpu": {"temp_c": c.get("temp"), "sm_mhz": c.get("sm")}}, False)
                applied.append({"action": c, "status": "applied"})
            elif t == "thermal_guard_off":
                if qwen_tools:
                    qwen_tools.THERMAL_GUARD.unlink(missing_ok=True)
                applied.append({"action": c, "status": "applied"})
            elif t == "stop_job" and qwen_tools:
                r = qwen_tools.job_stop(c.get("target"))
                applied.append({"action": c, "status": "applied" if r.get("ok") else r})
            elif t == "mark_stale_p1":
                ok = mark_p1_failed(c.get("target"))
                applied.append({"action": c, "status": "applied" if ok else "failed"})
            elif t == "strata_keeper":
                subprocess.run(
                    ['ssh', '-o', 'ConnectTimeout=8', 'desktop-direct',
                     'schtasks /run /tn StrataServeKeep'],
                    capture_output=True, timeout=40, creationflags=NO_WIN)
                applied.append({"action": c, "status": "applied"})
            else:
                applied.append({"action": c, "status": "observed"})
        except Exception as e:
            applied.append({"action": c, "status": f"failed: {type(e).__name__}"})
    return planned, applied


def record_case(report_id: int, title: str, dsf: str, decisions: dict,
                planned: list, applied: list, skills: list) -> None:
    try:
        rec = {"ts": datetime.now().strftime("%F %T"), "report_id": report_id,
               "title": title, "skills": skills, "decisions": decisions,
               "planned": planned, "applied": applied,
               "dsf_excerpt": (dsf or "")[:1200]}
        with open(CASE_LOG, "a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    except Exception as e:
        log(f"case log failed: {type(e).__name__}")


def perf_age_min(perf: dict):
    try:
        ts = perf.get("ts")
        return round((datetime.now() - datetime.strptime(ts, "%Y-%m-%d %H:%M:%S")).total_seconds() / 60, 1)
    except Exception:
        return None


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--no-fix", action="store_true")
    ap.add_argument("--days", type=int, default=7)
    a = ap.parse_args()
    health = ops._qwen_health()
    st = status_json()
    perf = ops.latest_perf()
    p1 = p1_stats()
    hist = history_7d(a.days)
    candidates = current_candidates(health, perf, p1)
    guard = qwen_tools.thermal_guard() if qwen_tools else {"active": False}
    metrics = {
        "health": health,
        "status": {k: st.get(k) for k in ("context", "memory", "msi", "engine", "gateway")}
        if isinstance(st, dict) else st,
        "perf_age_min": perf_age_min(perf),
        "latest_perf": {k: perf.get(k) for k in
                        ("ts", "warnings", "actions", "gpu", "live", "expert_slots",
                         "max_model_len", "agents", "runner", "queue", "ledger_age_min",
                         "runner_queue", "runner_quarantined", "quarantine_cards",
                         "engine_markers", "perf_last")},
        "runner": runner_stats(),
        "p1": p1,
        "jobs": (qwen_tools.job_list(10) if qwen_tools else {"jobs": []}),
        "thermal_guard": guard,
        "history_7d": hist,
        "candidates": candidates,
        "skills_used": SKILLS_DEFAULT,
    }
    prompt = (
        "你是 Qwen4 的维护管理员（DSF）。先全面分析最近 7 天趋势与当前状态，再决定本次维护动作；"
        "不要机械套固定阈值，按现状灵活判断。禁止改 parallel/ram-experts/context、重启 MSI/<phone>、"
        "杀用户进程；只能从 candidates 里选动作，不能发明动作。\n"
        "7 天历史在 history_7d：perf 趋势（功率/温度/SM/降频样本）、维护历史、P1 状态/失败模式、job 结果。"
        "当前状态在 latest_perf/p1/jobs/thermal_guard。\n"
        "规则：正常就 observe；高温且 SM<2000 可 thermal_guard_on；恢复可 thermal_guard_off；"
        "job 超时可 stop_job；P1 >45min 卡死可 mark_stale_p1；上游 down 可 strata_keeper。"
        "动作最多 4 个，宁少勿多；不确定就 observe 并说明缺口。\n"
        "输出两部分：\n"
        "1) 中文 Markdown 分析（≤14 行：7天趋势、当前异常、决策理由、风险、建议）；\n"
        "2) 末尾一个 ```json 块：{\"actions\":[{\"id\":\"candidate id\",\"reason\":\"...\"}],"
        "\"skills\":[\"使用的 skill\"],\"reason\":\"一句话\"}。\n\n"
        "数据：\n" + json.dumps(metrics, ensure_ascii=False)[:20000]
    )
    decisions = {}
    reasoning = ""
    try:
        meta = asyncio_run(ops.dsf_call(
            "你是 Qwen4 维护管理员，先分析后决策；只输出 Markdown + 末尾 JSON。",
            [{"role": "user", "content": prompt}], 2200, meta=True))
        dsf = meta["content"]
        reasoning = meta.get("reasoning") or ""
        if reasoning:
            dsf += "\n\n## DSF 思考\n" + reasoning[:6000]
        decisions = parse_decision(dsf)
    except Exception as e:
        dsf = ("## Qwen4 维护报告（模板 fallback）\n"
               f"- DSF 不可用：{type(e).__name__}: {e}\n"
               f"- Qwen upstream: {health.get('upstream_up')}\n"
               f"- 7d: {json.dumps(hist, ensure_ascii=False)[:1200]}\n"
               f"- 候选: {json.dumps(candidates, ensure_ascii=False)[:1200]}\n")
        decisions = {}
    skills = decisions.get("skills") if isinstance(decisions.get("skills"), list) else SKILLS_DEFAULT
    skills = [str(x)[:60] for x in skills][:8] or SKILLS_DEFAULT
    planned, applied = apply_decisions(decisions, candidates, a.no_fix)
    title = "Qwen4 7天维护分析 " + datetime.now().strftime("%F %H:%M")
    analysis = {"history_7d": hist, "candidates": candidates,
                "decisions": decisions, "dsf_reasoning": reasoning[:3000],
                "no_fix": bool(a.no_fix)}
    rid = ops.save_maintenance("hourly", title, dsf[:500], metrics, dsf,
                               [x.get("action") for x in applied],
                               analysis=analysis, skills=skills,
                               planned=planned, applied=applied)
    record_case(rid, title, dsf, decisions, planned, applied, skills)
    log(f"saved report #{rid} planned={len(planned)} applied={len(applied)} skills={skills}")
    print(json.dumps({"ok": True, "report_id": rid, "skills": skills,
                      "planned": planned, "applied": applied, "dsf": dsf[:500]},
                     ensure_ascii=False))
    return 0

def asyncio_run(coro):
    import asyncio
    return asyncio.run(coro)


if __name__ == "__main__":
    raise SystemExit(main())
