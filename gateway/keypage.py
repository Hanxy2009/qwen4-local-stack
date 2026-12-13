# -*- coding: utf-8 -*-
"""keypage.py — Tailscale-only API Key 管理页 (:8098)

- 只绑 127.0.0.1；由 `tailscale serve --https 10001` 暴露给 tailnet（手机 Tailscale 访问）
- 服务端读取 frontdoor_admin.key，调用 frontdoor 的 GET /v1/admin/keys（仅本机）
- 新建/撤销走 frontdoor.py CLI；frontdoor 每次请求重读 frontdoor_keys.json，无需重启
- 明文 key 只在创建响应里出现一次；页面不落盘
"""
import json
import re
import subprocess
import sys
from pathlib import Path

import httpx
import uvicorn
from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse

from qwen_admin_ops import router as admin_router
from qwen_admin_ui import ADMIN_PAGE

BASE = Path(r"C:\Users\WU\bin\qwen4api")
PY = r"C:\Program Files\Python312\python.exe"
FRONT = "http://127.0.0.1:18807"
PUBLIC_BASE = "https://wu-<pi-node>.<tailnet>.ts.net:8443/qwen4/v1"
PUBLIC_DOCS = "https://wu-<pi-node>.<tailnet>.ts.net:8443/qwen4/docs"
KEY_PAGE = "https://wu-<pi-node>.<tailnet>.ts.net:10001/"


def admin_key():
    try:
        return (BASE / "frontdoor_admin.key").read_text(encoding="utf-8").strip()
    except Exception:
        return ""


PAGE = r"""<!doctype html>
<html lang="zh-CN"><head>
<meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Qwen4 API Key 管理</title>
<style>
:root{--bg:#0b0d12;--card:#151922;--card2:#1c2230;--bd:#2a3242;--tx:#e6e9ef;--sec:#9aa4b2;--mut:#8b95a5;--acc:#5b8dee;--ok:#3fb950;--warn:#d29922;--bad:#f85149}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--tx);font:15px/1.6 -apple-system,"Segoe UI","Microsoft YaHei",sans-serif}
.wrap{max-width:860px;margin:0 auto;padding:22px 16px 70px}
h1{font-size:22px;margin:0 0 4px}h2{font-size:17px;margin:24px 0 10px}
p,li{color:#c7ced9}.muted{color:var(--sec)}.mut{color:var(--mut);font-size:12.5px}
.card{background:var(--card);border:1px solid var(--bd);border-radius:10px;padding:14px 16px;margin:10px 0}
.k{background:var(--card2);border:1px solid var(--bd);border-radius:5px;padding:1px 6px;font-family:Consolas,monospace;font-size:12.5px;color:#dbe4f0;word-break:normal;overflow-wrap:anywhere}
input,select{background:#0e1219;border:1px solid var(--bd);border-radius:6px;color:var(--tx);padding:8px 10px;font:14px Consolas,monospace;width:100%}
label{display:block;font-size:12.5px;color:var(--sec);margin:8px 0 3px}
button{border:0;border-radius:7px;padding:9px 14px;font:14px -apple-system,"Microsoft YaHei";cursor:pointer}
.primary{background:var(--acc);color:#fff}.ghost{background:var(--card2);color:var(--tx);border:1px solid var(--bd)}
.danger{background:rgba(248,81,73,.12);color:var(--bad);border:1px solid rgba(248,81,73,.35)}
.copy{background:var(--card2);color:var(--tx);border:1px solid var(--bd);padding:5px 9px;font-size:12.5px}
table{border-collapse:collapse;width:100%;font-size:13px}th,td{border:1px solid var(--bd);padding:7px 8px;text-align:left;vertical-align:top}th{background:var(--card2);color:#cfd6e2}
.grid{display:grid;grid-template-columns:1fr 1fr;gap:10px}@media(max-width:640px){.grid{grid-template-columns:1fr}}
.kv{display:grid;gap:8px}
.kvrow{display:grid;grid-template-columns:88px minmax(0,1fr);gap:8px;align-items:start;border:1px solid var(--bd);border-radius:8px;padding:8px 10px}
.kvl{color:var(--sec);font-size:12px;padding-top:2px}
.kvv{min-width:0}
.kvv .k{word-break:normal;overflow-wrap:anywhere}
@media(max-width:640px){.kvrow{grid-template-columns:1fr}.copy{float:none;display:inline-block;margin-top:6px}pre{white-space:pre-wrap;word-break:normal;overflow-wrap:anywhere}}
.badge{display:inline-block;padding:1px 8px;border-radius:999px;font-size:11.5px}
.ok{background:rgba(63,185,80,.12);color:var(--ok);border:1px solid rgba(63,185,80,.35)}
.bad{background:rgba(248,81,73,.12);color:var(--bad);border:1px solid rgba(248,81,73,.35)}
.hero{display:flex;gap:8px;flex-wrap:wrap;align-items:center}
pre{background:#0e1219;border:1px solid var(--bd);border-radius:8px;padding:12px;overflow:auto;font:12.5px/1.5 Consolas,monospace;color:#d7e0ee}
.hide{display:none}
.kurl{display:block;white-space:nowrap;overflow-x:auto;max-width:100%;padding:6px 8px;font-size:10px;letter-spacing:-.1px}
.copyfull{width:100%;min-height:44px;margin-top:8px;font-size:13px}
.prebar{display:flex;justify-content:flex-end;margin:8px 0 4px}.prebar .copy{float:none}
#newkey{background:rgba(63,185,80,.08);border:1px solid rgba(63,185,80,.35)}
</style></head><body><div class="wrap">
<h1>Qwen4 API Key 管理 <span class="badge ok">Tailscale only</span></h1>
<p class="mut">手机连 Tailscale 后访问本页；公网 8443 只暴露文档与 /v1，不暴露本页。Key 明文只在创建时显示一次。</p>

<div class="card">
<h2 style="margin-top:0">发给对方的两样东西</h2>
<div class="kv">
<div class="kvrow"><div class="kvl">文档</div><div class="kvv"><span class="k kurl" id="docs">__PUBLIC_DOCS__</span> <button class="copy copyfull" onclick="cp('docs')">复制完整文档地址</button></div></div>
<div class="kvrow"><div class="kvl">Base URL</div><div class="kvv"><span class="k kurl" id="base">__PUBLIC_BASE__</span> <button class="copy copyfull" onclick="cp('base')">复制完整 Base URL</button></div></div>
<div class="kvrow"><div class="kvl">模型</div><div class="kvv"><span class="k">qwen4</span>（本地）/ <span class="k">dsf</span>（云端）/ <span class="k">auto</span></div></div>
</div>
<p class="mut">对方只需要：文档网址 + 你新建的 API key。无需 Tailscale、无需内网地址。</p>
</div>

<div class="card" id="newkey" style="display:none">
<h2 style="margin-top:0">新 Key（只显示一次）</h2>
<div id="newkeybox"></div>
<button class="copy" onclick="cp('newkeytext')">复制 Key</button>
<p class="mut">关闭/刷新后无法再查看明文；丢失请 revoke 后重建。</p>
</div>

<h2>新建 Key</h2>
<div class="card">
<div class="grid">
<div><label>名称（给自己看）</label><input id="name" placeholder="例如 alice-laptop" value=""></div>
<div><label>模型权限</label><select id="models"><option value="qwen4,dsf" selected>qwen4,dsf（推荐）</option><option value="qwen4">仅 qwen4（本地）</option><option value="dsf">仅 dsf（云端）</option></select></div>
<div><label>RPM（每分钟请求）</label><input id="rpm" value="60"></div>
<div><label>每日请求数</label><input id="daily" value="1000"></div>
<div><label>每日成本上限（元，0=不限）</label><input id="cost" value="20"></div>
</div>
<p style="margin-top:12px"><button class="primary" onclick="createKey()">创建 Key</button> <span id="msg" class="mut"></span></p>
</div>

<h2>现有 Keys</h2>
<div class="card" style="padding:0;overflow:auto">
<table id="tbl"><thead><tr><th>名称</th><th>ID</th><th>模型</th><th>RPM</th><th>日请求</th><th>日成本</th><th>状态</th><th></th></tr></thead><tbody></tbody></table>
</div>
<p class="mut">列表来自 frontdoor /v1/admin/keys（仅本机 + admin key）；不显示 sha/明文。</p>

<h2>快速自测</h2>
<pre id="curl">curl __PUBLIC_BASE__/chat/completions \
  -H "Authorization: Bearer &lt;新 key&gt;" \
  -H "Content-Type: application/json" \
  -d '{"model":"qwen4","messages":[{"role":"user","content":"只回复 OK"}],"max_tokens":256}'</pre>
<p class="mut">本页由 WU qwen4api keypage :8098 提供；tailnet 10001 → 8098。</p>
</div>
<script>
const $ = id => document.getElementById(id);
function cp(id){const e=$(id); if(!e) return; const t=e.textContent; navigator.clipboard&&navigator.clipboard.writeText(t).then(()=>{e.style.outline='1px solid #3fb950';setTimeout(()=>e.style.outline='',600)}).catch(()=>{});}
document.querySelectorAll('pre').forEach(pre=>{const bar=document.createElement('div');bar.className='prebar';const b=document.createElement('button');b.type='button';b.className='copy';b.textContent='复制代码';b.onclick=()=>{const t=pre.textContent;navigator.clipboard&&navigator.clipboard.writeText(t).then(()=>{b.textContent='已复制';setTimeout(()=>b.textContent='复制代码',1200)}).catch(()=>{})};bar.appendChild(b);pre.parentNode.insertBefore(bar,pre)});
async function api(path, body){
  const r = await fetch(path, body?{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)}:{});
  const t = await r.text(); let j={}; try{j=JSON.parse(t)}catch(e){j={raw:t}};
  if(!r.ok) throw new Error((j.error&&(j.error.message||j.error))||j.detail||t);
  return j;
}
async function load(){
  const tb=$('tbl').querySelector('tbody'); tb.innerHTML='<tr><td colspan="8" class="mut">加载中…</td></tr>';
  try{
    const j=await api('/api/keys');
    const ks=(j.keys||j.data||j||[]);
    tb.innerHTML='';
    if(!ks.length){tb.innerHTML='<tr><td colspan="8" class="mut">还没有 key</td></tr>';return;}
    for(const k of ks){
      const tr=document.createElement('tr');
      const st=k.enabled===false?'<span class="badge bad">revoked</span>':'<span class="badge ok">active</span>';
      tr.innerHTML=`<td>${esc(k.name)}</td><td class="mut">${esc(k.id)}</td><td>${esc((k.models||[]).join(','))}</td><td>${k.rpm||''}</td><td>${k.daily||''}</td><td>${k.max_cost_yuan||''}</td><td>${st}</td><td><button class="danger" onclick="revoke('${esc(k.id)}')">撤销</button></td>`;
      tb.appendChild(tr);
    }
  }catch(e){tb.innerHTML='<tr><td colspan="8" style="color:#f85149">'+esc(e.message)+'</td></tr>';}
}
function esc(s){return String(s==null?'':s).replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));}
async function createKey(){
  const name=$('name').value.trim(); if(!name){$('msg').textContent='先填名称';return;}
  $('msg').textContent='创建中…';
  try{
    const j=await api('/api/keys',{name,models:$('models').value,rpm:+$('rpm').value,daily:+$('daily').value,cost:+$('cost').value});
    const key=j.key||'';
    $('newkey').style.display='block';
    $('newkeybox').innerHTML='<p><b>'+esc(name)+'</b></p><p><span class="k" id="newkeytext">'+esc(key)+'</span></p>'+(key?'':'<p class="mut">'+esc(j.stdout||'')+'</p>');
    $('msg').textContent='已创建';
    $('name').value='';
    load();
  }catch(e){$('msg').textContent='失败：'+e.message;}
}
async function revoke(id){
  if(!confirm('撤销 '+id+' ？该 key 会立即失效。')) return;
  try{await api('/api/revoke',{id}); load();}catch(e){alert('撤销失败：'+e.message);}
}
load();
</script></body></html>"""

def _wbr(u):
    return u.replace("/", "/<wbr>").replace(":", ":<wbr>")

PAGE = (PAGE.replace("__PUBLIC_BASE__", PUBLIC_BASE)
            .replace("__PUBLIC_DOCS__", PUBLIC_DOCS)
            .replace("__KEY_PAGE__", KEY_PAGE))

app = FastAPI(title="Qwen4 API Admin")
app.include_router(admin_router)


@app.get("/", response_class=HTMLResponse)
async def root():
    return HTMLResponse(ADMIN_PAGE)


@app.get("/admin", response_class=HTMLResponse)
async def admin_page():
    return HTMLResponse(ADMIN_PAGE)


@app.get("/api/keys")
async def list_keys():
    ak = admin_key()
    if not ak:
        return JSONResponse({"error": "frontdoor_admin.key missing"}, status_code=500)
    try:
        async with httpx.AsyncClient(timeout=10) as c:
            r = await c.get(FRONT + "/v1/admin/keys", headers={"X-Admin-Key": ak})
        return JSONResponse(r.json(), status_code=r.status_code)
    except Exception as e:
        return JSONResponse({"error": repr(e)[:160]}, status_code=502)


@app.post("/api/keys")
async def create_key(request: Request):
    body = await request.json()
    name = re.sub(r"[^A-Za-z0-9_.-]", "", str(body.get("name") or ""))[:40]
    if not name:
        return JSONResponse({"error": "name required"}, status_code=400)
    models = str(body.get("models") or "qwen4,dsf")
    models = ",".join(x for x in re.split(r"[,\s]+", models) if x in ("qwen4", "dsf")) or "qwen4"
    rpm = max(1, min(600, int(body.get("rpm") or 60)))
    daily = max(1, min(100000, int(body.get("daily") or 1000)))
    cost = max(0.0, min(10000.0, float(body.get("cost") or 20)))
    cmd = [PY, str(BASE / "frontdoor.py"), "key", "add", name,
           "--models", models, "--rpm", str(rpm), "--daily", str(daily), "--cost", str(cost)]
    try:
        p = subprocess.run(cmd, cwd=str(BASE), capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=30)
    except Exception as e:
        return JSONResponse({"error": repr(e)[:160]}, status_code=500)
    out = (p.stdout or "") + (p.stderr or "")
    m = re.search(r"(q4[a-z]-[A-Za-z0-9._-]{8,})", out)
    key = m.group(1) if m else ""
    if p.returncode != 0 and not key:
        return JSONResponse({"error": "key add failed", "stdout": out[-800:]}, status_code=500)
    return {"ok": True, "name": name, "models": models, "rpm": rpm, "daily": daily,
            "cost": cost, "key": key, "stdout": ("" if key else out[-800:])}


@app.post("/api/revoke")
async def revoke_key(request: Request):
    body = await request.json()
    kid = str(body.get("id") or "").strip()
    if not re.match(r"^[A-Za-z0-9_.-]{2,80}$", kid):
        return JSONResponse({"error": "bad id"}, status_code=400)
    cmd = [PY, str(BASE / "frontdoor.py"), "key", "revoke", kid]
    try:
        p = subprocess.run(cmd, cwd=str(BASE), capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=30)
    except Exception as e:
        return JSONResponse({"error": repr(e)[:160]}, status_code=500)
    out = (p.stdout or "") + (p.stderr or "")
    if p.returncode != 0:
        return JSONResponse({"error": "revoke failed", "stdout": out[-800:]}, status_code=500)
    return {"ok": True, "stdout": out[-400:]}


def main():
    port = 8098
    for i, a in enumerate(sys.argv):
        if a == "--port" and i + 1 < len(sys.argv):
            port = int(sys.argv[i + 1])
    uvicorn.run(app, host="127.0.0.1", port=port, log_level="info")


if __name__ == "__main__":
    main()
