# -*- coding: utf-8 -*-
r"""qwen4tasks.py — 本机 Qwen4 任务编排服务（:18806，FastAPI + SQLite + SSE）

设计（GLM-5.4 + Opus-5.5 双咨询定稿）：
- 薄编排，不引入 broker/工作流框架；复用 qwen4api 网关(:18805) 做推理与计费。
- 提交任务 → 暂停生产（协作式闸门）→ 保存断点 → 拆解 → 全算力执行 → 汇总 → 恢复生产。
- 对外协议：POST /v1/tasks 返回 task_id；GET /v1/tasks/{id}/stream 走 SSE 进度；
  执行期间输出「进度事件 + 子任务预览」，最终发 result 事件。
- 管理页：GET /admin（状态/任务列表/提交/暂停恢复/日志）。

用法：
  python qwen4tasks.py serve --port 18806
环境：需 qwen4api 网关已启动；MSI runner 任务名 WP_WU_RunnerD_5min。
"""
import json
import os
import sqlite3
import subprocess
import sys
import threading
import time
import uuid
from pathlib import Path

import uvicorn
from fastapi import FastAPI, Header, HTTPException, Request
from fastapi.responses import HTMLResponse, StreamingResponse

BASE = Path(__file__).resolve().parent
DB = BASE / "tasks.db"
ADMIN_KEY = (BASE / "admin.key").read_text(encoding="utf-8").strip() if (BASE / "admin.key").exists() else ""
GW = "http://127.0.0.1:18805"
MODEL = "qwen4-35b-a3b-ud-iq4_xs"
SSH = r"C:\Windows\System32\OpenSSH\ssh.exe"
RUNNER_TASK = "WP_WU_RunnerD_5min"
PAUSE_FLAG = Path(r"C:\Users\WU\.zcode\workspace\draft-bd9d7efd-f74a-49e9-bb66-c9098594fb23\llm_bench_20261206\ab_running.flag")
LOCK = Path(r"C:\Users\WU\.zcode\workspace\draft-bd9d7efd-f74a-49e9-bb66-c9098594fb23\llm_bench_20261206\runner_dual.lock")
LOCK2 = Path(r"C:\Users\WU\.zcode\workspace\draft-bd9d7efd-f74a-49e9-bb66-c9098594fb23\llm_bench_20261206\runner_batch_wu.lock")

app = FastAPI(title="qwen4tasks", version="0.1.0")
_events = {}   # task_id -> list[dict]
_cond = {}     # task_id -> threading.Condition
_jobs = {}     # task_id -> dict (in-memory live state)


def db():
    c = sqlite3.connect(DB, check_same_thread=False)
    c.execute("""CREATE TABLE IF NOT EXISTS tasks(
        id TEXT PRIMARY KEY, status TEXT, prompt TEXT, created REAL, updated REAL,
        subtasks TEXT, result TEXT, error TEXT, pause_info TEXT)""")
    c.commit()
    return c


def save(task):
    c = db()
    c.execute("INSERT OR REPLACE INTO tasks(id,status,prompt,created,updated,subtasks,result,error,pause_info)"
              " VALUES(?,?,?,?,?,?,?,?,?)",
              (task["id"], task["status"], task["prompt"], task["created"], time.time(),
               json.dumps(task.get("subtasks") or [], ensure_ascii=False),
               task.get("result"), task.get("error"), json.dumps(task.get("pause_info") or {}, ensure_ascii=False)))
    c.commit()
    c.close()


def emit(task_id, ev):
    ev = dict(ev)
    ev["ts"] = time.strftime("%F %T")
    _events.setdefault(task_id, []).append(ev)
    _cond.setdefault(task_id, threading.Condition()).acquire()
    try:
        _cond[task_id].notify_all()
    finally:
        _cond[task_id].release()


def llm(messages, max_tokens=1200, temperature=0.2):
    import urllib.request
    key = (BASE.parent / "qwen4api" / ".selftest_key").read_text(encoding="utf-8").strip()
    body = {"model": MODEL, "messages": messages, "max_tokens": max_tokens,
            "temperature": temperature, "stream": False}
    req = urllib.request.Request(GW + "/v1/chat/completions",
                                 data=json.dumps(body, ensure_ascii=False).encode(), method="POST")
    req.add_header("Content-Type", "application/json")
    req.add_header("Authorization", "Bearer " + key)
    with urllib.request.urlopen(req, timeout=900) as r:
        d = json.loads(r.read().decode())
    return (d["choices"][0]["message"]["content"] or "").strip()


def _ps_count(pattern):
    ps = ("@(Get-CimInstance Win32_Process -Filter \"Name='python.exe'\" "
          f"| Where-Object {{$_.CommandLine -match '{pattern}'}}).Count")
    try:
        r = subprocess.run(["powershell", "-NoProfile", "-Command", ps],
                           capture_output=True, text=True, timeout=40)
        return int((r.stdout or "0").strip().splitlines()[-1] or 0)
    except Exception:
        return 1


def runner_busy():
    # 以真实进程为准（陈旧锁会误判 45 分钟）
    if _ps_count("runner_dual|runner_batch") > 0:
        return True
    try:
        r = subprocess.run([SSH, "desktop-direct",
                            'powershell -NoProfile -Command "(Get-CimInstance Win32_Process -Filter \\"Name=\'python.exe\'\\" | Where-Object CommandLine -match \'agent_loop2\' | Measure-Object).Count"'],
                           capture_output=True, text=True, timeout=40)
        return int((r.stdout or "0").strip().splitlines()[-1]) > 0
    except Exception:
        return True


def _agents():
    try:
        r = subprocess.run([SSH, "desktop-direct",
                            'powershell -NoProfile -Command "(Get-CimInstance Win32_Process -Filter \\"Name=\'python.exe\'\\" | Where-Object CommandLine -match \'agent_loop2\' | Measure-Object).Count"'],
                           capture_output=True, text=True, timeout=40)
        return int((r.stdout or "0").strip().splitlines()[-1] or 0)
    except Exception:
        return 1


def _kill_agents():
    subprocess.run([SSH, "desktop-direct",
                    'powershell -NoProfile -Command "Get-CimInstance Win32_Process -Filter \\"Name=\'python.exe\'\\" | Where-Object CommandLine -match \'agent_loop2\' | ForEach-Object { Stop-Process -Id $_.ProcessId -Force }"'],
                   capture_output=True, text=True, timeout=60)


def _kill_runners():
    subprocess.run(["powershell", "-NoProfile", "-Command",
                    "Get-CimInstance Win32_Process -Filter \"Name='python.exe'\" | Where-Object {$_.CommandLine -match 'runner_dual|runner_batch'} | ForEach-Object { Stop-Process -Id $_.ProcessId -Force }"],
                   capture_output=True, text=True, timeout=60)
    for lk in (LOCK, LOCK2):
        try:
            lk.unlink(missing_ok=True)
        except Exception:
            pass


def pause_production(task):
    PAUSE_FLAG.write_text(f"task {task['id']} {time.strftime('%F %T')}", encoding="utf-8")
    t0 = time.time()
    # 阶段1：等当前卡片自然收口（≤90s）
    while time.time() - t0 < 90:
        if _agents() == 0:
            break
        time.sleep(5)
    graceful = _agents() == 0
    # 阶段2：还在跑就快速抢占（丢 1-2 张卡，稍后重试）
    if not graceful:
        emit(task["id"], {"type": "status", "status": "PAUSING", "msg": "快速抢占在跑卡片"})
        _kill_agents()
        t1 = time.time()
        while time.time() - t1 < 60 and _agents() > 0:
            time.sleep(3)
    # 阶段3：清理卡死的 runner 进程/锁，保证不占槽
    if _ps_count("runner_dual|runner_batch") > 0:
        _kill_runners()
    PAUSE_FLAG.unlink(missing_ok=True)  # 让后续 LLM 调用不被 runner 抢
    info = {"paused_at": time.strftime("%F %T"), "waited_s": round(time.time() - t0),
            "graceful": graceful}
    task["pause_info"] = info
    save(task)
    emit(task["id"], {"type": "paused", **info})
    return True


def resume_production(task):
    PAUSE_FLAG.unlink(missing_ok=True)
    subprocess.run(f'schtasks /run /tn {RUNNER_TASK}', shell=True, capture_output=True, timeout=60)
    emit(task["id"], {"type": "resumed", "at": time.strftime("%F %T")})


def decompose(prompt):
    sys_p = ("你是任务规划器。把用户任务拆成 2-5 个子任务，每个子任务 40-90 秒可完成（约 500-1500 字）。"
             "只输出 JSON：{\"subtasks\":[{\"title\":\"短标题\",\"prompt\":\"给执行者的完整指令\"}]}。"
             "子任务之间尽量独立；若任务很小，就只给 1 个子任务。")
    txt = llm([{"role": "system", "content": sys_p}, {"role": "user", "content": prompt}], max_tokens=800)
    try:
        s = txt[txt.index("{"): txt.rindex("}") + 1]
        obj = json.loads(s)
        subs = [x for x in obj.get("subtasks", []) if x.get("prompt")][:5]
        if subs:
            return subs
    except Exception:
        pass
    return [{"title": "整体任务", "prompt": prompt}]


def run_subtask(i, sub):
    out = llm([{"role": "system", "content": "你是执行者。直接完成子任务，输出结果正文，不要寒暄。"},
               {"role": "user", "content": sub["prompt"]}], max_tokens=1500)
    return out


def aggregate(prompt, subs, results):
    parts = []
    for s, r in zip(subs, results):
        parts.append(f"### 子任务：{s['title']}\n{r}")
    sys_p = ("你是汇总器。把下列子任务结果整合成对原始任务的一份完整答案：去重、消解冲突、保持事实一致，"
             "直接输出最终成果正文。")
    user = f"原始任务：{prompt}\n\n" + "\n\n".join(parts)
    return llm([{"role": "system", "content": sys_p}, {"role": "user", "content": user}], max_tokens=2000)


def worker(task_id):
    task = _jobs[task_id]
    try:
        task["status"] = "PAUSING"
        save(task)
        emit(task_id, {"type": "status", "status": "PAUSING", "msg": "暂停生产并保存断点"})
        if not pause_production(task):
            raise RuntimeError("pause_timeout")
        task["status"] = "DECOMPOSING"
        save(task)
        emit(task_id, {"type": "status", "status": "DECOMPOSING"})
        subs = decompose(task["prompt"])
        task["subtasks"] = subs
        save(task)
        emit(task_id, {"type": "decomposed", "count": len(subs),
                       "titles": [s["title"] for s in subs]})
        task["status"] = "RUNNING"
        save(task)
        results = []
        for i, s in enumerate(subs):
            emit(task_id, {"type": "progress", "step": i + 1, "total": len(subs), "msg": s["title"]})
            r = run_subtask(i, s)
            results.append(r)
            emit(task_id, {"type": "subtask_done", "idx": i + 1, "title": s["title"],
                           "preview": r[:200]})
        task["status"] = "AGGREGATING"
        save(task)
        emit(task_id, {"type": "status", "status": "AGGREGATING"})
        final = aggregate(task["prompt"], subs, results)
        task["result"] = final
        task["status"] = "DONE"
        save(task)
        emit(task_id, {"type": "result", "content": final})
    except Exception as e:
        task["status"] = "FAILED"
        task["error"] = repr(e)[:300]
        save(task)
        emit(task_id, {"type": "error", "msg": task["error"]})
    finally:
        try:
            resume_production(task)
        except Exception:
            pass
        emit(task_id, {"type": "end", "status": task["status"]})


def auth(key):
    if not key:
        raise HTTPException(401, "missing key")
    if ADMIN_KEY and key == ADMIN_KEY:
        return
    keys = {}
    try:
        keys = json.loads((BASE / "keys.json").read_text(encoding="utf-8"))
    except Exception:
        pass
    if key not in json.dumps(keys):
        raise HTTPException(403, "bad key")


@app.get("/health")
def health():
    return {"ok": True, "service": "qwen4tasks", "version": "0.1.0",
            "jobs": len(_jobs), "gateway": GW}


@app.post("/v1/tasks")
async def create_task(req: Request, x_api_key: str = Header(None, alias="X-Api-Key")):
    auth(x_api_key)
    body = await req.json()
    prompt = (body or {}).get("prompt") or ""
    if not prompt.strip():
        raise HTTPException(400, "prompt required")
    tid = "T-" + uuid.uuid4().hex[:8]
    task = {"id": tid, "status": "QUEUED", "prompt": prompt, "created": time.time(),
            "subtasks": [], "result": None, "error": None, "pause_info": {}}
    _jobs[tid] = task
    _events[tid] = []
    save(task)
    threading.Thread(target=worker, args=(tid,), daemon=True).start()
    return {"task_id": tid, "status": "QUEUED"}


@app.get("/v1/tasks/{tid}")
def get_task(tid: str, x_api_key: str = Header(None, alias="X-Api-Key")):
    auth(x_api_key)
    t = _jobs.get(tid)
    if t:
        return {"task_id": tid, "status": t["status"], "subtasks": t.get("subtasks"),
                "result": t.get("result"), "error": t.get("error"), "pause_info": t.get("pause_info")}
    c = db()
    row = c.execute("SELECT status,subtasks,result,error FROM tasks WHERE id=?", (tid,)).fetchone()
    c.close()
    if not row:
        raise HTTPException(404, "no such task")
    return {"task_id": tid, "status": row[0], "subtasks": json.loads(row[1] or "[]"),
            "result": row[2], "error": row[3]}


@app.get("/v1/tasks/{tid}/stream")
def stream(tid: str, x_api_key: str = Header(None, alias="X-Api-Key")):
    auth(x_api_key)

    def gen():
        sent = 0
        while True:
            evs = _events.get(tid, [])
            while sent < len(evs):
                yield "data: " + json.dumps(evs[sent], ensure_ascii=False) + "\n\n"
                sent += 1
            if evs and evs[-1].get("type") == "end":
                return
            time.sleep(0.5)

    return StreamingResponse(gen(), media_type="text/event-stream")


@app.post("/v1/pause")
def pause(x_api_key: str = Header(None, alias="X-Api-Key")):
    auth(x_api_key)
    PAUSE_FLAG.write_text("manual pause " + time.strftime("%F %T"), encoding="utf-8")
    return {"ok": True, "paused": True}


@app.post("/v1/resume")
def resume(x_api_key: str = Header(None, alias="X-Api-Key")):
    auth(x_api_key)
    PAUSE_FLAG.unlink(missing_ok=True)
    subprocess.run(f'schtasks /run /tn {RUNNER_TASK}', shell=True, capture_output=True, timeout=60)
    return {"ok": True, "resumed": True}


@app.get("/admin", response_class=HTMLResponse)
def admin():
    return ADMIN_HTML


ADMIN_HTML = """<!doctype html><html><head><meta charset="utf-8"><title>Qwen4 Tasks</title>
<style>body{background:#0F1013;color:#E8EAED;font:13px 'Microsoft YaHei UI',sans-serif;margin:16px}
.card{background:#16181D;border:1px solid #252830;border-radius:8px;padding:12px;margin-bottom:12px}
pre{background:#0B0C0F;padding:10px;border-radius:6px;max-height:320px;overflow:auto;white-space:pre-wrap}
button{background:#2E3542;color:#E8EAED;border:0;border-radius:6px;padding:6px 12px;margin-right:8px;cursor:pointer}
table{width:100%;border-collapse:collapse}td,th{border-bottom:1px solid #252830;padding:6px;text-align:left}
.mut{color:#8B8F9A}.ok{color:#8CBF8C}.bad{color:#D07070}</style></head><body>
<h2>Qwen4 Tasks · 管理页</h2>
<div class="card" id="sys">加载系统状态…</div>
<div class="card"><b>提交任务</b><br><textarea id="p" rows="4" style="width:100%;background:#0B0C0F;color:#E8EAED;border:1px solid #252830"></textarea>
<br><br><button onclick="submitTask()">提交</button>
<button onclick="act('pause')">暂停生产</button><button onclick="act('resume')">恢复生产</button>
<span class="mut" id="msg"></span></div>
<div class="card"><b>任务</b><table id="tasks"><tr><th>ID</th><th>状态</th><th>子任务</th><th>更新</th></tr></table></div>
<div class="card"><b>事件流</b><pre id="ev">（提交任务后显示）</pre></div>
<script>
const KEY = new URLSearchParams(location.search).get('key') || '';
async function j(u,o){o=o||{};o.headers=Object.assign({'X-Api-Key':KEY},o.headers||{});const r=await fetch(u,o);return r.json()}
async function tick(){try{const s=await j('/admin/status');document.getElementById('sys').innerHTML=s.html}catch(e){}}
async function list(){const d=await j('/admin/tasks');let h='<tr><th>ID</th><th>状态</th><th>子任务</th><th>更新</th></tr>';
for(const t of d.tasks){h+=`<tr><td>${t.id}</td><td>${t.status}</td><td>${t.n}</td><td class="mut">${t.updated}</td></tr>`}
document.getElementById('tasks').innerHTML=h}
function submitTask(){const p=document.getElementById('p').value;if(!p.trim())return;
j('/v1/tasks',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({prompt:p})}).then(r=>{
document.getElementById('msg').textContent='已提交 '+r.task_id;watch(r.task_id);list()})}
function watch(id){const es=new EventSource('/v1/tasks/'+id+'/stream?k='+encodeURIComponent(KEY));
const ev=document.getElementById('ev');ev.textContent='';es.onmessage=e=>{const d=JSON.parse(e.data);
ev.textContent+=(d.type+' '+d.ts+' '+JSON.stringify(d).slice(0,300)+'\\n');ev.scrollTop=ev.scrollHeight;
if(d.type==='end'){es.close();list()}}}
function act(a){j('/v1/'+a,{method:'POST'}).then(r=>document.getElementById('msg').textContent=a+' ok')}
setInterval(tick,3000);setInterval(list,5000);tick();list();
</script></body></html>"""


@app.get("/admin/status")
def admin_status(x_api_key: str = Header(None, alias="X-Api-Key")):
    auth(x_api_key)
    try:
        import urllib.request
        key = (BASE.parent / "qwen4api" / ".selftest_key").read_text(encoding="utf-8").strip()
        req = urllib.request.Request(GW + "/system/status")
        req.add_header("Authorization", "Bearer " + key)
        d = json.loads(urllib.request.urlopen(req, timeout=8).read())
        eng = d.get("engine", {})
        msi = d.get("msi", {})
        html = (f"serve <span class='ok'>{d.get('backend',{}).get('status','?')}</span> · "
                f"GPU {msi.get('power','?')}W / {msi.get('temp','?')}C · "
                f"上下文 {eng.get('context',{}).get('n_ctx','?')} · "
                f"输入 {eng.get('totals',{}).get('prompt_tokens',0):,} 输出 {eng.get('totals',{}).get('output_tokens',0):,}")
    except Exception as e:
        html = f"<span class='bad'>gateway 读取失败 {repr(e)[:80]}</span>"
    return {"html": html}


@app.get("/admin/tasks")
def admin_tasks(x_api_key: str = Header(None, alias="X-Api-Key")):
    auth(x_api_key)
    c = db()
    rows = c.execute("SELECT id,status,updated,subtasks FROM tasks ORDER BY created DESC LIMIT 30").fetchall()
    c.close()
    out = []
    for r in rows:
        try:
            n = len(json.loads(r[3] or "[]"))
        except Exception:
            n = 0
        out.append({"id": r[0], "status": r[1], "n": n,
                    "updated": time.strftime("%H:%M:%S", time.localtime(r[2] or 0))})
    return {"tasks": out}


def main():
    port = 18806
    if "serve" in sys.argv and "--port" in sys.argv:
        port = int(sys.argv[sys.argv.index("--port") + 1])
    c = db()
    c.execute("UPDATE tasks SET status='FAILED', error='interrupted by restart' "
              "WHERE status IN ('QUEUED','PAUSING','DECOMPOSING','RUNNING','AGGREGATING')")
    c.commit()
    c.close()
    uvicorn.run(app, host="127.0.0.1", port=port, log_level="warning")


if __name__ == "__main__":
    main()
