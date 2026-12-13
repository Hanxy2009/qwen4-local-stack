# -*- coding: utf-8 -*-
"""qwen_admin_ops.py — Qwen4 API 管理台后端（队列/请求/DSF 输出/维护/对话）

挂在 keypage :8098 上，tailnet 10001 访问；不额外开端口。
只读 P1 SQLite + qwen4api health；写自己的 qwen_admin.sqlite3（对话/维护报告）。
DSF 调用统一走 frontdoor :18807，key 只从 default.key.txt 读取。
"""
from __future__ import annotations

import json
import os
import re
import sqlite3
import statistics
import subprocess
import time
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Optional

import httpx
from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

try:
    import qwen_tools
except Exception:
    qwen_tools = None

BASE = Path(r"C:\Users\WU\bin\qwen4api")
P1_DIR = Path(r"C:\Users\WU\.zcode\workspace\draft-bd9d7efd-f74a-49e9-bb66-c9098594fb23\llm_bench_20261206")
P1_DB = Path(os.environ.get("P1_DB", str(P1_DIR / "p1_orchestrator.sqlite3")))
P1_URL = os.environ.get("P1_URL", "http://127.0.0.1:18808")
FRONT = "http://127.0.0.1:18807"
QWEN_HEALTH = "http://127.0.0.1:18805/health"
KEY_FILE = BASE / "default.key.txt"
ADMIN_DB = Path(os.environ.get("QWEN_ADMIN_DB", str(BASE / "qwen_admin.sqlite3")))
LOG_DIR = Path(r"C:\Users\WU\bin\logs")
SKILL_FILE = Path(r"C:\Users\WU\.zcode\skills\qwen4-local-dispatcher\SKILL.md")
MEM_FILE = Path(r"C:\Users\WU\.zcode\cli\memories\projects\draft-e4653ea7-8ee3-4711-9d87-bd440cd51e2f-72807ea00b8b4ece\memory\zcode-qwen4-dispatcher.md")
AGENTS_FILE = Path(r"C:\Users\WU\.zcode\AGENTS.md")

router = APIRouter()


def now() -> str:
    return datetime.now().strftime("%F %T")


def _conn(path: Path, write: bool = False) -> sqlite3.Connection:
    con = sqlite3.connect(str(path), timeout=20)
    con.row_factory = sqlite3.Row
    if write:
        con.execute("PRAGMA journal_mode=WAL")
    return con


def ensure_admin_db() -> None:
    con = _conn(ADMIN_DB, True)
    con.executescript("""
    CREATE TABLE IF NOT EXISTS admin_chat (
      id INTEGER PRIMARY KEY AUTOINCREMENT,
      session_id TEXT, role TEXT, content TEXT, meta TEXT, created_at TEXT
    );
    CREATE TABLE IF NOT EXISTS maintenance_reports (
      id INTEGER PRIMARY KEY AUTOINCREMENT,
      kind TEXT, title TEXT, summary TEXT, metrics_json TEXT,
      dsf_output TEXT, actions_json TEXT, created_at TEXT
    );
    CREATE INDEX IF NOT EXISTS idx_chat_sess ON admin_chat(session_id, id);
    """)
    cols = {r[1] for r in con.execute("PRAGMA table_info(maintenance_reports)")}
    for col in ("analysis_json", "skills_json", "planned_json", "applied_json"):
        if col not in cols:
            con.execute(f"ALTER TABLE maintenance_reports ADD COLUMN {col} TEXT DEFAULT ''")
    con.commit()
    con.close()


ensure_admin_db()


def _key() -> str:
    try:
        return KEY_FILE.read_text(encoding="utf-8").strip()
    except Exception:
        return ""


def _p1_has_project(con: sqlite3.Connection) -> bool:
    try:
        return any(r[1] == "project" for r in con.execute("PRAGMA table_info(requests)"))
    except Exception:
        return False


def _p1_rows(sql: str, args: tuple = ()) -> list[sqlite3.Row]:
    if not P1_DB.exists():
        return []
    con = _conn(P1_DB)
    try:
        return con.execute(sql, args).fetchall()
    except Exception:
        return []
    finally:
        con.close()


def _parse_ts(s: str) -> Optional[datetime]:
    try:
        return datetime.strptime(s, "%F %T")
    except Exception:
        return None


def _avg_duration_s() -> float:
    rows = _p1_rows(
        "SELECT created_at,finished_at FROM requests WHERE status='completed' "
        "AND finished_at IS NOT NULL AND finished_at!='' ORDER BY id DESC LIMIT 20")
    vals = []
    for r in rows:
        a, b = _parse_ts(r["created_at"] or ""), _parse_ts(r["finished_at"] or "")
        if a and b:
            vals.append(max(5, (b - a).total_seconds()))
    return float(statistics.median(vals)) if vals else 90.0


def _qwen_health() -> dict:
    try:
        r = httpx.get(QWEN_HEALTH, timeout=6)
        return r.json() if r.status_code == 200 else {"error": r.status_code}
    except Exception as e:
        return {"error": type(e).__name__}


def queue_snapshot() -> dict:
    rows = _p1_rows(
        "SELECT * FROM requests WHERE status IN ('queued','running','verifying') "
        "ORDER BY created_at ASC LIMIT 50")
    avg = _avg_duration_s()
    now_dt = datetime.now()
    active = []
    for i, r in enumerate(rows):
        created = _parse_ts(r["created_at"] or "") or now_dt
        started = _parse_ts(r["started_at"] or "") or created
        elapsed = max(0, (now_dt - started).total_seconds())
        if r["status"] == "queued":
            eta = avg * (i + 1)
        else:
            eta = max(10.0, avg - elapsed)
        ev = _p1_rows(
            "SELECT type,payload FROM events WHERE request_id=? ORDER BY id DESC LIMIT 1",
            (r["id"],))
        stage = "排队中"
        if ev:
            try:
                p = json.loads(ev[0]["payload"])
                stage = p.get("stage") or p.get("message") or ev[0]["type"]
            except Exception:
                stage = ev[0]["type"]
        active.append({
            "position": i + 1,
            "request_id": r["id"],
            "project": (r["project"] if _has_project(r) else "unclassified"),
            "status": r["status"],
            "stage": stage,
            "prompt": (r["prompt"] or "")[:180],
            "created_at": r["created_at"],
            "elapsed_s": round(elapsed, 1),
            "eta_s": round(eta, 1),
            "eta_at": (now_dt + timedelta(seconds=eta)).strftime("%F %T"),
        })
    return {
        "now": now(),
        "engine": "Qwen4 single-request; logical queue only",
        "avg_task_s": round(avg, 1),
        "active": active,
        "active_count": len(active),
        "qwen": _qwen_health(),
    }


def _has_project(row: sqlite3.Row) -> bool:
    try:
        return "project" in row.keys() and bool(row["project"])
    except Exception:
        return False


def requests_list(limit: int = 60) -> dict:
    if not P1_DB.exists():
        return {"items": [], "counts": {}}
    con = _conn(P1_DB)
    try:
        has = _p1_has_project(con)
        cols = "id,project,prompt,priority,status,created_at,finished_at,error" if has else \
               "id,NULL AS project,prompt,priority,status,created_at,finished_at,error"
        rows = con.execute(
            f"SELECT {cols} FROM requests ORDER BY created_at DESC, id DESC LIMIT ?", (limit,)).fetchall()
        counts = {}
        for r in con.execute("SELECT status,COUNT(*) n FROM requests GROUP BY status"):
            counts[r["status"]] = r["n"]
        items = [{
            "id": r["id"], "project": r["project"] or "unclassified",
            "prompt": (r["prompt"] or "")[:200], "priority": r["priority"],
            "status": r["status"], "created_at": r["created_at"],
            "finished_at": r["finished_at"], "error": r["error"],
        } for r in rows]
        return {"items": items, "counts": counts}
    finally:
        con.close()


def request_detail(req_id: str) -> dict:
    if not P1_DB.exists():
        return {}
    con = _conn(P1_DB)
    try:
        has = _p1_has_project(con)
        cols = "id,project,prompt,priority,status,created_at,finished_at,error,final_json" if has else \
               "id,NULL AS project,prompt,priority,status,created_at,finished_at,error,final_json"
        r = con.execute(f"SELECT {cols} FROM requests WHERE id=?", (req_id,)).fetchone()
        if not r:
            return {}
        ev = []
        for e in con.execute("SELECT id,seq,type,payload,created_at FROM events "
                             "WHERE request_id=? ORDER BY id", (req_id,)):
            try:
                payload = json.loads(e["payload"])
            except Exception:
                payload = {"raw": e["payload"]}
            ev.append({"id": e["id"], "seq": e["seq"], "type": e["type"],
                       "payload": payload, "created_at": e["created_at"]})
        arts = [dict(a) for a in con.execute(
            "SELECT id,path,sha256,type,summary FROM artifacts WHERE request_id=? ORDER BY id",
            (req_id,))]
        out = {k: r[k] for k in r.keys()}
        if out.get("final_json"):
            try:
                out["final"] = json.loads(out["final_json"])
            except Exception:
                out["final"] = None
        out.pop("final_json", None)
        out["project"] = out.get("project") or "unclassified"
        out["events"] = ev
        out["artifacts"] = arts
        return out
    finally:
        con.close()


def dsf_outputs(limit: int = 120) -> dict:
    if not P1_DB.exists():
        return {"groups": [], "maintenance": []}
    con = _conn(P1_DB)
    groups = {}
    try:
        has = _p1_has_project(con)
        cols = "r.id,r.project,r.prompt,r.status,r.created_at" if has else \
               "r.id,NULL AS project,r.prompt,r.status,r.created_at"
        rows = con.execute(
            f"SELECT {cols},e.type,e.payload,e.created_at e_created "
            "FROM requests r JOIN events e ON e.request_id=r.id "
            "WHERE e.type IN ('plan','verify','final') ORDER BY e.id DESC LIMIT ?",
            (limit,)).fetchall()
        for r in rows:
            g = groups.setdefault(r["id"], {
                "request_id": r["id"], "project": r["project"] or "unclassified",
                "prompt": (r["prompt"] or "")[:180], "status": r["status"],
                "created_at": r["created_at"], "outputs": [],
            })
            try:
                payload = json.loads(r["payload"])
            except Exception:
                payload = {"raw": r["payload"]}
            g["outputs"].append({"type": r["type"], "payload": payload,
                                 "created_at": r["e_created"]})
    finally:
        con.close()
    con = _conn(ADMIN_DB)
    try:
        maint = [dict(x) for x in con.execute(
            "SELECT id,kind,title,summary,metrics_json,dsf_output,actions_json,created_at "
            "FROM maintenance_reports ORDER BY id DESC LIMIT 30")]
    finally:
        con.close()
    return {"groups": list(groups.values()), "maintenance": maint}


def _brief(text: str, n: int = 220) -> str:
    s = re.sub(r"\s+", " ", str(text or "")).strip()
    return s[:n]


def _card_summary(answer: str, prompt: str, status: str = "") -> str:
    s = str(answer or "")
    s = re.sub(r"C:[\\/][^\s`，。；)）]+", "[本地路径]", s)
    s = re.sub(r"[`*_#>]+", "", s)
    s = re.sub(r"\s+", " ", s).strip()
    p = re.sub(r"C:[\\/][^\s`，。；)）]+", "[本地文件]", str(prompt or ""))
    p = re.sub(r"[`*_#>]+", "", p)
    p = re.sub(r"\s+", " ", p).strip()
    if status == "failed" or re.search(r"抱歉|未能完成|缺口|执行失败|error", s, re.I):
        return _brief(p, 180)
    return _brief(s, 220) or _brief(p, 180)


def dsf_cards(limit: int = 80) -> dict:
    """DSF 输出卡片索引：只返回摘要，详情按需拉取。"""
    if not P1_DB.exists():
        return {"projects": [], "total": 0}
    con = _conn(P1_DB)
    try:
        has = _p1_has_project(con)
        cols = "r.id,r.project,r.prompt,r.status,r.created_at,r.finished_at" if has else \
               "r.id,NULL AS project,r.prompt,r.status,r.created_at,r.finished_at"
        rows = con.execute(
            f"SELECT {cols},"
            "MAX(CASE WHEN e.type='final' THEN e.payload END) final_payload,"
            "MAX(CASE WHEN e.type='plan' THEN e.payload END) plan_payload,"
            "MAX(CASE WHEN e.type='verify' THEN e.payload END) verify_payload,"
            "COUNT(e.id) n_events "
            "FROM requests r LEFT JOIN events e ON e.request_id=r.id "
            "WHERE e.type IN ('plan','verify','final') "
            "GROUP BY r.id ORDER BY r.created_at DESC, r.id DESC LIMIT ?",
            (limit,)).fetchall()
        cards = []
        for r in rows:
            final = {}
            plan = {}
            verify = {}
            for key, dst in (("final_payload", final), ("plan_payload", plan),
                             ("verify_payload", verify)):
                try:
                    dst.update(json.loads(r[key]) if r[key] else {})
                except Exception:
                    pass
            answer = final.get("answer_core") or final.get("answer") or ""
            summary = _card_summary(answer, r["prompt"] or "", r["status"])
            if not summary:
                summary = _card_summary(final.get("closure") or "", r["prompt"] or "", r["status"])
            usage = final.get("usage") or {}
            cards.append({
                "request_id": r["id"], "project": r["project"] or "unclassified",
                "prompt": _brief(r["prompt"], 160), "status": r["status"],
                "created_at": r["created_at"], "finished_at": r["finished_at"],
                "summary": summary,
                "subtasks": plan.get("subtasks") or [],
                "verdict": verify.get("verdict") or "",
                "usage": {
                    "qwen_pct": (usage.get("qwen4_local") or {}).get("percent_tokens"),
                    "dsf_cost": (usage.get("deepseek") or {}).get("cost_yuan"),
                    "net_saved": (usage.get("local_saved") or {}).get("net_saved_yuan"),
                    "total_tokens": usage.get("total_tokens"),
                },
                "final_at": (r["finished_at"] or r["created_at"]),
            })
        projects = {}
        for c in cards:
            projects.setdefault(c["project"], []).append(c)
        return {
            "projects": [{"project": k, "count": len(v), "cards": v}
                         for k, v in sorted(projects.items(), key=lambda kv: -len(kv[1]))],
            "total": len(cards),
        }
    finally:
        con.close()


def dsf_detail(req_id: str) -> dict:
    """单个请求的 DSF 对话卡片详情：plan/verify/final + artifacts。"""
    if not P1_DB.exists():
        return {}
    con = _conn(P1_DB)
    try:
        has = _p1_has_project(con)
        cols = "id,project,prompt,status,created_at,finished_at" if has else \
               "id,NULL AS project,prompt,status,created_at,finished_at"
        r = con.execute(f"SELECT {cols} FROM requests WHERE id=?", (req_id,)).fetchone()
        if not r:
            return {}
        outputs = []
        for e in con.execute(
                "SELECT type,payload,created_at FROM events WHERE request_id=? "
                "AND type IN ('plan','verify','final') ORDER BY id", (req_id,)):
            try:
                payload = json.loads(e["payload"])
            except Exception:
                payload = {"raw": e["payload"]}
            outputs.append({"type": e["type"], "payload": payload,
                            "created_at": e["created_at"]})
        return {"request_id": req_id, "project": r["project"] or "unclassified",
                "prompt": r["prompt"], "status": r["status"],
                "created_at": r["created_at"], "finished_at": r["finished_at"],
                "outputs": outputs}
    finally:
        con.close()


def maintenance_detail(report_id: int) -> dict:
    con = _conn(ADMIN_DB)
    try:
        r = con.execute(
            "SELECT id,kind,title,summary,metrics_json,dsf_output,actions_json,created_at,"
            "analysis_json,skills_json,planned_json,applied_json "
            "FROM maintenance_reports WHERE id=?", (report_id,)).fetchone()
        return dict(r) if r else {}
    finally:
        con.close()


def latest_perf() -> dict:
    files = sorted(LOG_DIR.glob("hourly_perf_*.json"))
    if not files:
        return {}
    p = files[-1]
    try:
        d = json.loads(p.read_text(encoding="utf-8"))
        d["_file"] = str(p)
        return d
    except Exception:
        return {"_file": str(p), "error": "unreadable"}


def maintenance_list(limit: int = 50, compact: bool = False) -> dict:
    con = _conn(ADMIN_DB)
    try:
        rows = [dict(x) for x in con.execute(
            "SELECT id,kind,title,summary,metrics_json,dsf_output,actions_json,created_at,"
            "analysis_json,skills_json,planned_json,applied_json "
            "FROM maintenance_reports ORDER BY id DESC LIMIT ?", (limit,))]
    finally:
        con.close()
    if compact:
        for r in rows:
            r["dsf_preview"] = (r.pop("dsf_output", "") or "")[:400]
            r.pop("metrics_json", None)
            r["actions"] = r.pop("actions_json", "")
    return {"reports": rows, "latest_perf": latest_perf(),
            "thermal_guard": (qwen_tools.thermal_guard() if qwen_tools else {"active": False})}


def save_maintenance(kind: str, title: str, summary: str,
                     metrics: dict, dsf_output: str, actions: list,
                     analysis: dict | None = None, skills: list | None = None,
                     planned: list | None = None, applied: list | None = None) -> int:
    con = _conn(ADMIN_DB, True)
    try:
        cur = con.execute(
            "INSERT INTO maintenance_reports(kind,title,summary,metrics_json,dsf_output,"
            "actions_json,created_at,analysis_json,skills_json,planned_json,applied_json) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?)",
            (kind, title, summary, json.dumps(metrics, ensure_ascii=False),
             dsf_output, json.dumps(actions, ensure_ascii=False), now(),
             json.dumps(analysis or {}, ensure_ascii=False),
             json.dumps(skills or [], ensure_ascii=False),
             json.dumps(planned or actions, ensure_ascii=False),
             json.dumps(applied or [], ensure_ascii=False)))
        con.commit()
        return int(cur.lastrowid)
    finally:
        con.close()


async def dsf_call(system: str, messages: list[dict],
                   max_tokens: int = 2048, meta: bool = False):
    key = _key()
    if not key:
        raise RuntimeError("default.key.txt missing")
    body = {"model": "dsf", "messages": [{"role": "system", "content": system}] + messages,
            "max_tokens": max_tokens, "temperature": 0.2}
    async with httpx.AsyncClient(timeout=httpx.Timeout(240, connect=10)) as cli:
        r = await cli.post(FRONT.rstrip("/") + "/v1/chat/completions",
                           headers={"Authorization": "Bearer " + key,
                                    "Content-Type": "application/json"}, json=body)
    if r.status_code != 200:
        raise RuntimeError(f"frontdoor {r.status_code}: {r.text[:200]}")
    j = r.json()
    msg = (j.get("choices") or [{}])[0].get("message", {}) or {}
    content = msg.get("content") or ""
    reasoning = msg.get("reasoning") or msg.get("reasoning_content") or ""
    if meta:
        return {"content": content, "reasoning": reasoning}
    return content


def _skill_excerpt(n: int = 5000) -> str:
    try:
        return SKILL_FILE.read_text(encoding="utf-8", errors="replace")[:n]
    except Exception:
        return ""


def _mem_excerpt(n: int = 3000) -> str:
    try:
        return MEM_FILE.read_text(encoding="utf-8", errors="replace")[:n]
    except Exception:
        return ""


def _agents_excerpt(n: int = 2500) -> str:
    try:
        s = AGENTS_FILE.read_text(encoding="utf-8", errors="replace")
        i = s.find("## 本地 Qwen4 调度")
        return s[i:i + n] if i >= 0 else s[:n]
    except Exception:
        return ""


def admin_system(query: str = "") -> str:
    q = queue_snapshot()
    m = maintenance_list(3)
    perf = m.get("latest_perf") or {}
    ctx = {
        "queue": q,
        "jobs": (qwen_tools.job_list(8) if qwen_tools else {"jobs": []}),
        "latest_perf": {k: perf.get(k) for k in
                        ("ts", "warnings", "actions", "gpu", "live", "expert_slots", "agents", "queue")},
        "recent_maintenance": [
            {"at": x.get("created_at"), "summary": (x.get("summary") or "")[:300]}
            for x in m.get("reports", [])[:3]],
    }
    harness = ""
    try:
        if os.environ.get("QWEN_HARNESS", "1") != "0":
            import qwen_harness
            harness = qwen_harness.context(query, max_chars=3000, max_skills=2,
                                           max_mem=1, include_body=False)
    except Exception:
        harness = ""
    return (
        "你是 Qwen4 的独立管理员（DeepSeek Flash），不是 ZCode 会话。只负责 Qwen4 API 相关事务："
        "队列/放行时间、功率/解码、API 请求分析、路由与故障修复。"
        "硬规则：Qwen 引擎单请求，禁止建议 parallel=2/--batch/--ram-experts；不重启 MSI/<phone>；"
        "不泄露 key/凭据；不伪造指标；不确定就说不确定。"
        "回答用户时先给结论，再给依据/动作；需要执行任务时建议用 `/run <任务>`（会创建 P1 编排请求），"
        "不要声称自己执行了命令。\n\n"
        "当前快照：\n" + json.dumps(ctx, ensure_ascii=False)[:7000] +
        "\n\n路由纪律（摘要）：\n" + _agents_excerpt(1400) +
        "\n\n技能摘要：\n" + _skill_excerpt(2200) +
        "\n\n记忆摘要：\n" + _mem_excerpt(1200) +
        ("\n\n按本次问题检索到的 skill/memory：\n" + harness if harness else "")
    )


async def support_answer(question: str) -> dict:
    q = queue_snapshot()
    system = (
        "你是 Qwen4 API 客服/排队调度员。只基于给定 queue 快照回答：当前排第几、前面几个、"
        "预计多久放行、为什么拥挤、建议何时重试。不要承诺快照里没有的数字；"
        "如果 queue 为空就说当前无排队。回答 3-6 行中文。"
    )
    msg = [{"role": "user", "content": "queue=" + json.dumps(q, ensure_ascii=False) +
            "\n\n用户问题：" + question}]
    reasoning = ""
    try:
        meta = await dsf_call(system, msg, 1200, meta=True)
        ans, reasoning = meta["content"], meta.get("reasoning") or ""
    except Exception as e:
        ans = f"客服暂时不可用：{type(e).__name__}。当前活跃 {q['active_count']} 个请求。"
    return {"answer": ans, "reasoning": reasoning, "queue": q}


async def chat_reply(message: str, session_id: str = "admin") -> dict:
    # /run 是唯一执行入口，其余只答
    dispatch = None
    m = re.match(r"^\s*/run\s+(.+)$", message, re.S)
    if m:
        dispatch = await p1_dispatch(m.group(1).strip(), "chat-dispatch")
    con = _conn(ADMIN_DB, True)
    try:
        con.execute("INSERT INTO admin_chat(session_id,role,content,meta,created_at) "
                    "VALUES(?,?,?,?,?)", (session_id, "user", message, "", now()))
        con.commit()
        history = con.execute(
            "SELECT role,content FROM admin_chat WHERE session_id=? ORDER BY id DESC LIMIT 12",
            (session_id,)).fetchall()
    finally:
        con.close()
    msgs = [{"role": r["role"], "content": r["content"]} for r in reversed(history)]
    reasoning = ""
    quick = (not dispatch and len(message) <= 90
             and re.search(r"队列|排队|放行|功率|温度|解码|状态|卡住|job", message, re.I)
             and not re.search(r"为什么|分析|建议|修复|排查|总结|方案", message, re.I))
    if dispatch:
        ans = (f"已创建 Qwen4 编排请求：{dispatch.get('request_id', '')}\n\n"
               f"可在「请求」页查看进度；P1 状态：{dispatch.get('status', '')}")
    elif quick:
        q = queue_snapshot()
        perf = latest_perf()
        gpu = perf.get("gpu") or {}
        jobs = qwen_tools.job_list(5).get("jobs", []) if qwen_tools else []
        running = [j for j in jobs if j.get("status") == "running"]
        ans = (f"当前队列 {q.get('active_count', 0)} 个；Qwen queue_busy={bool((q.get('qwen') or {}).get('queue_busy'))}。\n"
               f"最近采样 {perf.get('ts', '—')}：{gpu.get('power_w', '—')}W / {gpu.get('temp_c', '—')}°C / "
               f"{gpu.get('sm_mhz', '—')}MHz / decode {((perf.get('live') or {}).get('tok_s') or '—')} tok/s。\n"
               f"后台 job：{len(running)} 个运行中" + ("：" + "、".join(j.get('id','') for j in running) if running else "。"))
        reasoning = "quick-status: 本地快照，未调用 DSF"
    else:
        try:
            meta = await dsf_call(admin_system(message), msgs, 1200, meta=True)
            ans, reasoning = meta["content"], meta.get("reasoning") or ""
        except Exception as e:
            ans = f"管理员模型暂不可用：{type(e).__name__}: {e}"
    con = _conn(ADMIN_DB, True)
    try:
        con.execute("INSERT INTO admin_chat(session_id,role,content,meta,created_at) "
                    "VALUES(?,?,?,?,?)",
                    (session_id, "assistant", ans,
                     json.dumps({"dispatch": dispatch, "reasoning": reasoning[:6000]}
                                if (dispatch or reasoning) else {}, ensure_ascii=False), now()))
        con.commit()
    finally:
        con.close()
    return {"answer": ans, "reasoning": reasoning, "dispatch": dispatch}


async def p1_dispatch(prompt: str, project: str) -> dict:
    key = _key()
    if not key:
        return {"error": "default.key.txt missing"}
    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(30, connect=5)) as cli:
            async with cli.stream(
                "POST", P1_URL.rstrip("/") + "/v1/orchestrations",
                headers={"Authorization": "Bearer " + key,
                         "Content-Type": "application/json"},
                json={"model": "auto", "stream": True, "priority": "external",
                      "project": project,
                      "messages": [{"role": "user", "content": prompt}]},
            ) as r:
                rid = r.headers.get("x-request-id", "")
                return {"request_id": rid, "status": r.status_code}
    except Exception as e:
        return {"error": f"{type(e).__name__}: {e}"}


def chat_history(session_id: str = "admin", limit: int = 40) -> dict:
    con = _conn(ADMIN_DB)
    try:
        rows = [dict(x) for x in con.execute(
            "SELECT id,role,content,meta,created_at FROM admin_chat "
            "WHERE session_id=? ORDER BY id DESC LIMIT ?", (session_id, limit))]
        return {"items": list(reversed(rows))}
    finally:
        con.close()


# ---------------- HTTP 路由 ----------------
@router.get("/health")
async def health():
    return {"ok": True, "service": "qwen4-admin", "p1_db": str(P1_DB)}


@router.get("/api/queue")
async def api_queue():
    return queue_snapshot()


@router.post("/api/support")
async def api_support(request: Request):
    body = await request.json()
    return await support_answer(str(body.get("question") or "现在排队多久？"))


@router.get("/api/requests")
async def api_requests(limit: int = 60):
    return requests_list(limit)


@router.get("/api/requests/{req_id}")
async def api_request_detail(req_id: str):
    d = request_detail(req_id)
    if not d:
        return JSONResponse({"error": "not found"}, status_code=404)
    return d


@router.get("/api/dsf_outputs")
async def api_dsf_outputs(limit: int = 120):
    return dsf_outputs(limit)


@router.get("/api/dsf_cards")
async def api_dsf_cards(limit: int = 80):
    return dsf_cards(limit)


@router.get("/api/dsf_detail/{req_id}")
async def api_dsf_detail(req_id: str):
    return dsf_detail(req_id)


@router.get("/api/maintenance")
async def api_maintenance(limit: int = 50, compact: int = 0):
    return maintenance_list(limit, bool(compact))


@router.get("/api/maintenance/{report_id}")
async def api_maintenance_detail(report_id: int):
    return maintenance_detail(report_id)


@router.get("/api/jobs")
async def api_jobs(limit: int = 20):
    if qwen_tools is None:
        return {"jobs": [], "error": "tool gateway unavailable"}
    return qwen_tools.job_list(limit)


@router.post("/api/jobs/{job_id}/stop")
async def api_job_stop(job_id: str):
    if qwen_tools is None:
        return JSONResponse({"error": "tool gateway unavailable"}, status_code=503)
    return qwen_tools.job_stop(job_id)


@router.post("/api/maintenance/run")
async def api_maintenance_run(fix: int = 1):
    log = LOG_DIR / "qwen_hourly_ops.log"
    try:
        args = [r"C:\Program Files\Python312\python.exe",
                str(BASE / "qwen_hourly_ops.py")]
        if not fix:
            args.append("--no-fix")
        subprocess.Popen(
            args, cwd=str(BASE), stdout=open(log, "a", encoding="utf-8"),
            stderr=subprocess.STDOUT, creationflags=0x08000000)
        return {"ok": True, "message": "已启动一次巡检" + ("（含自愈）" if fix else "（只诊断）") + "，完成后刷新"}
    except Exception as e:
        return JSONResponse({"error": f"{type(e).__name__}: {e}"}, status_code=500)


@router.get("/api/chat/history")
async def api_chat_history(session_id: str = "admin", limit: int = 40):
    return chat_history(session_id, limit)


@router.post("/api/chat")
async def api_chat(request: Request):
    body = await request.json()
    msg = str(body.get("message") or "").strip()
    if not msg:
        return JSONResponse({"error": "message required"}, status_code=400)
    return await chat_reply(msg, str(body.get("session_id") or "admin")[:64])


@router.post("/api/dispatch")
async def api_dispatch(request: Request):
    body = await request.json()
    prompt = str(body.get("prompt") or "").strip()
    if not prompt:
        return JSONResponse({"error": "prompt required"}, status_code=400)
    return await p1_dispatch(prompt, str(body.get("project") or "admin-dispatch")[:80])
