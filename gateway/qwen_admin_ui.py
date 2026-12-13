# -*- coding: utf-8 -*-
"""qwen_admin_ui.py — Qwen4 API 管理台单页（队列/请求/DSF输出/维护/对话/Keys）"""

ADMIN_PAGE = r"""<!doctype html>
<html lang="zh-CN"><head>
<meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">
<title>Qwen4 API 管理台</title><link rel="icon" href="data:,">
<style>
:root{--bg:#f7f8fa;--fg:#17181c;--sub:#7b8190;--line:#e7eaf0;--card:#fff;--card2:#f4f6f9;--chip:#eef1f6;--acc:#3d5afe;--acc2:#eaeeff;--ok:#1a9e6b;--warn:#e5484d;--gold:#f5a623;--shadow:0 6px 24px rgba(20,24,40,.06)}
@media(prefers-color-scheme:dark){:root{--bg:#111318;--fg:#e8eaee;--sub:#8b919c;--line:#20242c;--card:#181b21;--card2:#1b1f27;--chip:#232733;--acc:#7d93ff;--acc2:#1e2748;--ok:#3ddc97;--warn:#ff6b6b;--gold:#f5c451;--shadow:0 6px 24px rgba(0,0,0,.28)}}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--fg);font:14px/1.55 -apple-system,"PingFang SC","Microsoft YaHei",sans-serif}
#app{max-width:1100px;margin:0 auto;padding:0 12px 70px}
.top{position:sticky;top:0;z-index:20;background:var(--bg);padding:12px 0 8px;border-bottom:1px solid var(--line)}
.top h1{font-size:21px;margin:0 0 6px;display:flex;align-items:center;gap:8px;flex-wrap:wrap}
.badge{font-size:11px;padding:1px 8px;border-radius:999px;border:1px solid var(--line);color:var(--sub);font-weight:400}
.badge.ok{color:var(--ok);border-color:rgba(26,158,107,.35);background:rgba(26,158,107,.08)}
.badge.bad{color:var(--warn);border-color:rgba(229,72,77,.35);background:rgba(229,72,77,.08)}
.badge.warn{color:var(--gold);border-color:rgba(245,166,35,.35);background:rgba(245,166,35,.08)}
nav{display:flex;gap:4px;overflow:auto;padding:6px 0 0}
nav button{border:0;background:transparent;color:var(--sub);padding:7px 10px;border-radius:8px;cursor:pointer;font:13px inherit;white-space:nowrap}
nav button.on{background:var(--acc2);color:var(--acc);font-weight:600}
.page{display:none;padding-top:14px}.page.on{display:block}
.card{background:var(--card);border:1px solid var(--line);border-radius:12px;padding:14px;margin:10px 0;box-shadow:var(--shadow)}
.card h2{font-size:15px;margin:0 0 8px}.muted{color:var(--sub);font-size:12.5px}
.chips{display:flex;gap:6px;flex-wrap:wrap;margin:6px 0}
.chip{background:var(--chip);border-radius:999px;padding:3px 9px;font-size:12px;color:var(--sub)}
.row{display:flex;gap:10px;align-items:flex-start;padding:10px 0;border-bottom:1px solid var(--line)}
.row:last-child{border-bottom:0}.grow{flex:1;min-width:0}
.mono{font-family:Consolas,"Cascadia Mono",monospace;font-size:12px;word-break:break-all}
button.act{background:var(--acc);color:#fff;border:0;border-radius:7px;padding:7px 11px;cursor:pointer;font:13px inherit}
button.ghost{background:var(--card2);color:var(--fg);border:1px solid var(--line);border-radius:7px;padding:6px 10px;cursor:pointer;font:12.5px inherit}
input,select,textarea{background:var(--card2);color:var(--fg);border:1px solid var(--line);border-radius:7px;padding:8px 10px;font:13px inherit;width:100%}
textarea{min-height:64px;resize:vertical}
pre{background:#0e1219;color:#d7e0ee;border-radius:8px;padding:10px;overflow:auto;font:12px/1.5 Consolas,monospace;max-width:100%}
code{font-family:Consolas,monospace;background:var(--chip);padding:1px 5px;border-radius:4px;font-size:12px}
.md h1,.md h2,.md h3{margin:10px 0 4px}.md p{margin:4px 0}.md ul{margin:4px 0 4px 20px}.md table{border-collapse:collapse;table-layout:fixed;width:100%;font-size:12.5px}.md th,.md td{border:1px solid var(--line);padding:4px 6px}
details{margin:6px 0}summary{cursor:pointer;color:var(--sub);font-size:12.5px}
.kv{display:grid;grid-template-columns:110px minmax(0,1fr);gap:4px 8px;font-size:12.5px}.kv b{color:var(--sub);font-weight:500}.kv span{min-width:0;overflow-wrap:anywhere;word-break:break-word}
.empty{color:var(--sub);text-align:center;padding:18px;font-size:13px}
.chatbox{height:52vh;overflow:auto;border:1px solid var(--line);border-radius:10px;padding:10px;background:var(--card2)}
.msg{margin:8px 0;padding:8px 10px;border-radius:10px;max-width:92%;white-space:normal}
.msg.user{margin-left:auto;background:var(--acc2)}.msg.assistant{background:var(--card);border:1px solid var(--line)}
.msg .who{font-size:11px;color:var(--sub);margin-bottom:3px}
.chatbar{display:flex;gap:8px;margin-top:8px;align-items:flex-end}
.table{width:100%;border-collapse:collapse;table-layout:fixed;font-size:12.5px}.table td,.table th{overflow-wrap:anywhere;word-break:break-word}.table th,.table td{border-bottom:1px solid var(--line);padding:7px 6px;text-align:left;vertical-align:top}
.table th{color:var(--sub);font-weight:500}.pill{display:inline-block;padding:0 6px;border-radius:999px;font-size:11px;background:var(--chip);color:var(--sub)}
.pill.ok{color:var(--ok)}.pill.bad{color:var(--warn)}.pill.run{color:var(--acc)}
.flex{display:flex;gap:8px;flex-wrap:wrap;align-items:center}
.toolbar{display:flex;gap:8px;align-items:center;margin:6px 0 10px}
.toolbar input{flex:1;min-width:0}
.dsf-card{position:relative;border:1px solid var(--line);border-radius:10px;padding:10px 11px 26px;margin:8px 0;background:var(--card);cursor:pointer;transition:border-color .15s,transform .15s}
.dsf-card:hover{border-color:var(--acc);transform:translateY(-1px)}
.dsf-card .dsf-top{display:flex;gap:6px;align-items:center;flex-wrap:wrap}
.dsf-card .dsf-sum{font-size:13px;margin-top:4px;color:var(--fg);display:-webkit-box;-webkit-line-clamp:2;-webkit-box-orient:vertical;overflow:hidden}
.dsf-card .dsf-meta{font-size:11.5px;color:var(--sub);margin-top:5px;padding-right:74px}
.dsf-open{position:absolute;right:10px;bottom:8px;font-size:11.5px;color:var(--acc);white-space:nowrap}
.dsf-card:hover .dsf-open{text-decoration:underline}
.dsf-date{margin:14px 0 2px;font-size:12px;color:var(--sub);font-weight:600}
.loading{padding:16px;color:var(--sub);font-size:13px;text-align:center}
.skel{height:12px;border-radius:6px;background:linear-gradient(90deg,var(--chip),var(--card2),var(--chip));background-size:200% 100%;animation:sk 1.2s infinite;margin:7px 0}
@keyframes sk{0%{background-position:200% 0}100%{background-position:-200% 0}}
.msg.typing{color:var(--sub);font-size:12.5px}.msg.typing:after{content:'…';animation:dots 1.2s infinite}@keyframes dots{0%,20%{content:'.'}40%{content:'..'}60%,100%{content:'...'}}
.modal{display:none;position:fixed;inset:0;background:rgba(10,14,24,.46);z-index:100;padding:12px;overflow:auto}
.modal.on{display:block}
.modal-card{max-width:820px;margin:5vh auto;background:var(--card);border:1px solid var(--line);border-radius:14px;box-shadow:0 20px 60px rgba(0,0,0,.28);padding:14px;max-height:86vh;overflow:auto}
.modal-card h2{font-size:16px;margin:0 0 8px;padding-right:36px}
.modal-close{position:sticky;top:0;float:right;border:0;background:var(--card2);color:var(--fg);border-radius:50%;width:30px;height:30px;font-size:18px;cursor:pointer}
.dsf-msg{border-left:3px solid var(--acc);padding:7px 10px;margin:8px 0;background:var(--card2);border-radius:0 8px 8px 0}
.dsf-msg.verify{border-left-color:var(--gold)}.dsf-msg.final{border-left-color:var(--ok)}
.dsf-msg .who{font-size:11px;color:var(--sub);margin-bottom:3px}
@media(max-width:700px){.kv{grid-template-columns:78px minmax(0,1fr)}.top h1{font-size:18px}.row{flex-direction:column}pre{white-space:pre-wrap;word-break:break-all}.table td,.table th{word-break:break-all}.modal{padding:0}.modal-card{margin:0;border-radius:0;max-height:100vh;min-height:100vh}}
</style></head><body><div id="app">
<div class="top">
<h1>Qwen4 API 管理台 <span class="badge" id="stQwen">Qwen …</span><span class="badge" id="stQueue">队列 …</span></h1>
<nav id="nav">
<button data-tab="queue" class="on">队列</button><button data-tab="requests">请求</button>
<button data-tab="dsf">DSF</button><button data-tab="maint">维护</button>
<button data-tab="chat">对话</button><button data-tab="keys">Keys</button>
</nav>
</div>

<section class="page on" id="p-queue">
<div class="card"><h2>当前队列</h2><div id="qSummary" class="muted">加载中…</div><div id="qRows"></div></div>
<div class="card"><h2>问客服（DSF）</h2><div class="flex"><input id="supportQ" placeholder="例如：现在排队第几？大概多久放行？"><button class="act" onclick="askSupport()">询问</button></div><div id="supportA" class="md" style="margin-top:10px"></div></div>
</section>

<section class="page" id="p-requests">
<div class="card"><h2>API 请求 <span class="muted" id="reqCount"></span></h2><div class="toolbar"><input id="reqFilter" placeholder="筛选项目 / 请求 id / 内容" oninput="renderRequests()"><button class="ghost" onclick="loadRequests(true)">刷新</button></div><div id="reqList"><div class="loading">加载中…</div></div></div>
</section>

<section class="page" id="p-dsf">
<div class="card"><h2>DeepSeek 输出 <span class="muted">管理员 DSF 整理 · 按项目 / 日期</span></h2><div class="toolbar"><input id="dsfFilter" placeholder="筛选项目 / 请求 / 摘要" oninput="renderDsf()"><button class="ghost" onclick="loadDsf(true)">刷新</button></div><div id="dsfGroups"><div class="loading">加载中…</div></div></div>
<div class="card"><h2>日常维护输出</h2><div id="dsfMaint"></div></div>
</section>

<section class="page" id="p-maint">
<div class="card"><h2>每小时巡检</h2><div class="flex"><button class="act" onclick="runMaint()">立即巡检（含自愈）</button><span class="muted" id="maintMsg"></span></div><div id="maintLatest"><div class="loading">加载中…</div></div></div>
<div class="card"><h2>后台 Job</h2><div id="maintJobs"></div></div>
<div class="card"><h2>历史报告</h2><div id="maintList"></div></div>
</section>

<section class="page" id="p-chat">
<div class="card"><h2>Qwen4 管理员（独立 DSF Agent）</h2>
<div class="muted">只管 Qwen4：队列/放行、功率/解码、API 分析、路由与修复建议；`/run &lt;任务&gt;` 才会创建编排请求。</div>
<div class="chatbox" id="chatBox"></div>
<div class="chatbar"><textarea id="chatInput" placeholder="问排队、功率、请求问题；或 /run 计算 17*23" onkeydown="if(event.key==='Enter'&&(event.ctrlKey||event.metaKey)){event.preventDefault();sendChat()}"></textarea><button class="act" id="chatSend" onclick="sendChat()">发送</button></div>
</div>
</section>

<section class="page" id="p-keys">
<div class="card"><h2>新建 Key</h2><div class="flex">
<input id="kName" placeholder="名称" style="flex:1;min-width:120px">
<select id="kModels" style="width:170px"><option value="qwen4,dsf">qwen4,dsf</option><option value="qwen4">仅 qwen4</option><option value="dsf">仅 dsf</option></select>
<input id="kRpm" value="60" style="width:80px"><input id="kDaily" value="1000" style="width:90px"><input id="kCost" value="20" style="width:80px">
<button class="act" onclick="createKey()">创建</button></div><div class="muted" id="kMsg" style="margin-top:6px"></div></div>
<div class="card"><h2>现有 Keys</h2><div id="keyList"></div></div>
</section>
</div>

<div class="modal" id="modal" onclick="if(event.target===this)closeModal()">
<div class="modal-card" id="modalCard"><button class="modal-close" onclick="closeModal()">×</button><div id="modalBody"></div></div>
</div>
<script>
const $=id=>document.getElementById(id);
const esc=s=>String(s==null?'':s).replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const _memCache=new Map();
function lsGet(k){try{const x=JSON.parse(localStorage.getItem(k)||'null');if(x&&x.t&&Date.now()-x.t<300000)return x.v}catch(e){}return null;}
function lsSet(k,v){try{localStorage.setItem(k,JSON.stringify({t:Date.now(),v}))}catch(e){}}
function openModal(html){$('modalBody').innerHTML=html;$('modal').classList.add('on');document.body.style.overflow='hidden';}
function closeModal(){$('modal').classList.remove('on');document.body.style.overflow='';}
function loadingHtml(t){return '<div class="loading">'+esc(t||'加载中…')+'</div>';}
function mdLite(src){
  let s=esc(src||''); const blocks=[];
  s=s.replace(/```(\w*)\n([\s\S]*?)```/g,(m,l,c)=>{blocks.push('<pre><code>'+c+'</code></pre>');return '\u0000B'+(blocks.length-1)+'\u0000';});
  s=s.replace(/(?:^\|.*\|\s*$\n?){2,}/gm,block=>{
    const rows=block.trim().split('\n').map(r=>r.trim()).filter(Boolean);
    if(rows.length<2||!/^\|?\s*:?-{2,}/.test(rows[1]))return block;
    const cells=r=>r.replace(/^\||\|$/g,'').split('|').map(x=>x.trim());
    let h='<table><thead><tr>'+cells(rows[0]).map(x=>'<th>'+x+'</th>').join('')+'</tr></thead><tbody>';
    for(let i=2;i<rows.length;i++)h+='<tr>'+cells(rows[i]).map(x=>'<td>'+x+'</td>').join('')+'</tr>';
    return h+'</tbody></table>';
  });
  s=s.replace(/^### (.*)$/gm,'<h3>$1</h3>').replace(/^## (.*)$/gm,'<h2>$1</h2>').replace(/^# (.*)$/gm,'<h1>$1</h1>');
  s=s.replace(/^\s*[-*] (.*)$/gm,'<li>$1</li>');
  s=s.replace(/(<li>[\s\S]*?<\/li>)(?!\s*<li>)/g,'<ul>$1</ul>');
  s=s.replace(/`([^`\n]+)`/g,'<code>$1</code>').replace(/\*\*([^*\n]+)\*\*/g,'<b>$1</b>');
  s=s.replace(/\[([^\]]+)\]\((https?:[^)\s]+)\)/g,'<a href="$2" target="_blank" rel="noopener">$1</a>');
  s=s.replace(/\n/g,'<br>');
  blocks.forEach((b,i)=>{s=s.replace('\u0000B'+i+'\u0000',b);});
  return '<div class="md">'+s+'</div>';
}
async function api(path,opt){opt=opt||{};const method=(opt.method||'GET').toUpperCase();const key=method+' '+path;if(method==='GET'){const c=_memCache.get(key);if(c&&Date.now()-c.t<8000)return c.v;}const r=await fetch(path,opt);const t=await r.text();let j={};try{j=JSON.parse(t)}catch(e){j={raw:t}};if(!r.ok)throw new Error((j.error&&(j.error.message||j.error))||j.detail||t);if(method==='GET')_memCache.set(key,{t:Date.now(),v:j});return j;}
function reasonHtml(r){return r?'<details><summary>DSF 思考</summary><pre>'+esc(r)+'</pre></details>':'';}
function pill(s){let c=(s==='completed'||s==='done')?'ok':((s==='failed'||s==='timeout')?'bad':(s==='running'||s==='queued'?'run':''));return '<span class="pill '+c+'">'+esc(s||'')+'</span>';}
const tabAt={};
function setTab(t){document.querySelectorAll('nav button').forEach(b=>b.classList.toggle('on',b.dataset.tab===t));document.querySelectorAll('.page').forEach(p=>p.classList.toggle('on',p.id==='p-'+t));const load={queue:loadQueue,requests:loadRequests,dsf:loadDsf,maint:loadMaint,chat:loadChat,keys:loadKeys}[t];if(t==='queue'){loadQueue();return;}if(load&&Date.now()-(tabAt[t]||0)>20000){tabAt[t]=Date.now();load();}}
document.querySelectorAll('nav button').forEach(b=>b.onclick=()=>setTab(b.dataset.tab));

async function loadQueue(){
  try{const q=await api('/api/queue');const h=q.qwen||{};
    const qok=!!h.upstream_up; $('stQwen').textContent=h.error?'Qwen 检测超时':(qok?'Qwen 在线':'Qwen 离线');$('stQwen').className='badge '+(qok?'ok':(h.error?'warn':'bad'));
    $('stQueue').textContent='活跃 '+q.active_count+' · 均值 '+q.avg_task_s+'s';$('stQueue').className='badge '+(q.active_count?'warn':'ok');
    $('qSummary').innerHTML='引擎：'+esc(q.engine||'')+' · qwen queue_busy='+esc(String(!!h.queue_busy));
    const rows=(q.active||[]).map(x=>`<div class="row"><div class="grow"><div><b>#${x.position}</b> <span class="mono">${esc(x.request_id)}</span> ${pill(x.status)} <span class="chip">${esc(x.project)}</span></div><div class="muted">${esc(x.stage)} · 已等 ${x.elapsed_s}s · 预计 ${x.eta_s}s（${esc(x.eta_at)}）</div><div class="mono">${esc(x.prompt)}</div></div></div>`).join('');
    $('qRows').innerHTML=rows||'<div class="empty">当前无排队</div>';
  }catch(e){$('qSummary').textContent='队列读取失败：'+e.message;}
}
async function askSupport(){const q=$('supportQ').value.trim()||'现在排队多久？';$('supportA').innerHTML='思考中…';try{const r=await api('/api/support',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({question:q})});$('supportA').innerHTML=mdLite(r.answer);}catch(e){$('supportA').innerHTML='<span style="color:var(--warn)">'+esc(e.message)+'</span>';}}

let REQ_DATA=null;
async function loadRequests(force){const c=lsGet('q4_req');if(c&&!force){REQ_DATA=c;renderRequests();}if(!c)$('reqList').innerHTML=loadingHtml('加载请求…');try{const r=await api('/api/requests?limit=40');REQ_DATA=r;lsSet('q4_req',r);renderRequests();}catch(e){$('reqList').innerHTML='<div class="empty">'+esc(e.message)+'</div>';}}
function renderRequests(){if(!REQ_DATA)return;const q=(($('reqFilter')||{}).value||'').toLowerCase();const items=(REQ_DATA.items||[]).filter(x=>!q||((x.id+' '+x.project+' '+x.prompt).toLowerCase().includes(q)));$('reqCount').textContent=JSON.stringify(REQ_DATA.counts||{});$('reqList').innerHTML=items.map(x=>`<div class="row"><div class="grow"><div><span class="mono">${esc(x.id)}</span> ${pill(x.status)} <span class="chip">${esc(x.project)}</span></div><div class="muted">${esc(x.created_at)} · ${esc((x.prompt||'').slice(0,120))}</div></div><button class="ghost" onclick="openReq('${esc(x.id)}')">详情</button></div>`).join('')||'<div class="empty">暂无请求</div>';}
async function openReq(id){openModal(loadingHtml('加载请求详情…'));try{const d=await api('/api/requests/'+encodeURIComponent(id));const ev=(d.events||[]).map(e=>`<details ${e.type==='final'?'open':''}><summary>${esc(e.type)} · ${esc(e.created_at)}</summary>${e.type==='final'&&e.payload.answer?mdLite(e.payload.answer):'<pre>'+esc(JSON.stringify(e.payload,null,2))+'</pre>'}</details>`).join('');openModal(`<h2>请求 ${esc(id)}</h2><div class="kv"><b>项目</b><span>${esc(d.project)}</span><b>状态</b><span>${pill(d.status)}</span><b>创建</b><span>${esc(d.created_at)}</span><b>完成</b><span>${esc(d.finished_at||'—')}</span><b>Prompt</b><span class="mono">${esc(d.prompt)}</span>${d.error?'<b>错误</b><span>'+esc(d.error)+'</span>':''}</div>${ev}`);}catch(e){openModal('<h2>请求详情</h2><div class="empty">'+esc(e.message)+'</div>');}}

let DSF_DATA=null;
async function loadDsf(force){const c=lsGet('q4_dsf');if(c&&!force){DSF_DATA=c;renderDsf();}if(!c)$('dsfGroups').innerHTML=loadingHtml('加载 DSF 卡片…');try{const d=await api('/api/dsf_cards?limit=60');DSF_DATA=d;lsSet('q4_dsf',d);renderDsf();loadDsfMaint();}catch(e){$('dsfGroups').innerHTML='<div class="empty">'+esc(e.message)+'</div>';}}
function renderDsf(){if(!DSF_DATA)return;const q=(($('dsfFilter')||{}).value||'').toLowerCase();let html='';for(const p of (DSF_DATA.projects||[])){const cards=(p.cards||[]).filter(c=>!q||((c.project+' '+c.request_id+' '+c.prompt+' '+c.summary).toLowerCase().includes(q)));if(!cards.length)continue;html+=`<div class="dsf-date">${esc(p.project)} · ${cards.length} 张</div>`;let last='';for(const c of cards){const day=(c.created_at||'').slice(0,10);if(day!==last){html+=`<div class="dsf-date">${esc(day)}</div>`;last=day;}const u=c.usage||{};const meta=[c.status,c.final_at?('完成 '+c.final_at):'',c.verdict?('验收 '+c.verdict):'',u.total_tokens?('token '+u.total_tokens):'',u.qwen_pct!=null?('本地 '+u.qwen_pct+'%'):'',u.net_saved!=null?('省 ¥'+u.net_saved):''].filter(Boolean).map(x=>esc(x)).join(' · ');html+=`<div class="dsf-card" onclick="openDsf('${esc(c.request_id)}')"><div class="dsf-top"><span class="mono">${esc(c.request_id)}</span> ${pill(c.status)} <span class="chip">${esc(c.project)}</span></div><div class="dsf-sum">${esc(c.summary||c.prompt||'（无摘要）')}</div><div class="dsf-meta">${meta} <span class="dsf-open">查看对话 ›</span></div></div>`;}} $('dsfGroups').innerHTML=html||'<div class="empty">暂无 DSF 输出</div>';}
async function loadDsfMaint(){try{const m=await api('/api/maintenance?compact=1&limit=8');$('dsfMaint').innerHTML=(m.reports||[]).map(r=>`<div class="dsf-card" onclick="openMaint(${r.id})"><div class="dsf-top"><span class="chip">${esc(r.kind||'hourly')}</span><span class="muted">${esc(r.created_at)}</span><span class="dsf-open">打开 ›</span></div><div class="dsf-sum">${esc(r.title||'')} — ${esc((r.summary||r.dsf_preview||'').slice(0,120))}</div></div>`).join('')||'<div class="empty">暂无维护输出</div>';}catch(e){}}
function dsfPayloadHtml(o){const p=o.payload||{};if(o.type==='plan'){return `<div class="dsf-msg"><div class="who">DSF 规划 · ${esc(o.created_at)}</div><div>${esc(p.goal||'')}</div><ul>${(p.subtasks||[]).map(s=>`<li><b>${esc(s.id||'')}</b> ${esc(s.title||'')}${(s.deps||[]).length?' · deps '+esc((s.deps||[]).join(',')):''}</li>`).join('')}</ul></div>`;}if(o.type==='verify'){return `<div class="dsf-msg verify"><div class="who">DSF 验收 · ${esc(o.created_at)}</div><div><b>${esc(p.verdict||'')}</b></div>${mdLite(p.notes||'')}</div>`;}const u=p.usage||{};return `<div class="dsf-msg final"><div class="who">DSF 最终答复 · ${esc(o.created_at)}</div>${mdLite(p.answer_core||p.answer||'')}${p.closure?'<details open><summary>收尾复盘</summary>'+mdLite(p.closure)+'</details>':''}${u.markdown?'<details><summary>Token / 成本</summary>'+mdLite(u.markdown)+'</details>':''}${reasonHtml(p.dsf_reasoning||p.reasoning||'')}</div>`;}
async function openDsf(id){openModal(loadingHtml('加载 DSF 对话卡片…'));try{const d=await api('/api/dsf_detail/'+encodeURIComponent(id));openModal(`<h2>${esc(d.project)} · <span class="mono">${esc(id)}</span></h2><div class="kv"><b>状态</b><span>${pill(d.status)}</span><b>创建</b><span>${esc(d.created_at)}</span><b>完成</b><span>${esc(d.finished_at||'—')}</span><b>任务</b><span>${esc(d.prompt)}</span></div>${(d.outputs||[]).map(dsfPayloadHtml).join('')||'<div class="empty">暂无输出</div>'}`);}catch(e){openModal('<h2>DSF 卡片</h2><div class="empty">'+esc(e.message)+'</div>');}}

async function loadMaint(){const c=lsGet('q4_maint');if(c){renderMaint(c.m,c.j);}try{const [m,j]=await Promise.all([api('/api/maintenance?compact=1&limit=12'),api('/api/jobs')]);lsSet('q4_maint',{m,j});renderMaint(m,j);}catch(e){$('maintList').innerHTML='<div class="empty">'+esc(e.message)+'</div>';}}
function renderMaint(m,j){const p=m.latest_perf||{};const g=p.gpu||{};const guard=m.thermal_guard||{};const live=p.live||{};const liveTxt=live.state?`${live.state} · queued ${live.queued??0} · tok_s ${live.tok_s??'—'}`:'—';const lastAct=(m.reports&&m.reports[0]&&m.reports[0].actions)||'';const actTxt=(lastAct&&lastAct!=='[]'&&lastAct!=='')?lastAct:'无（当前正常）';$('maintLatest').innerHTML=`<div class="kv"><b>最近采样</b><span>${esc(p.ts||'—')}</span><b>GPU</b><span>${esc(g.power_w||'—')}W · ${esc(g.temp_c||'—')}°C · ${esc(g.sm_mhz||'—')}MHz · util ${esc(g.util||'—')}%</span><b>Live</b><span>${esc(liveTxt)}</span><b>热保护</b><span>${guard.active?'<span class="pill bad">ON</span> '+esc(guard.until||''):'<span class="pill ok">OFF</span>'}</span><b>自愈</b><span>热保护 · stale job 自动停止 · 上游 keeper；最近动作：${esc(actTxt)}</span><b>Warnings</b><span>${esc((p.warnings||[]).join('; ')||'无')}</span></div>`;const jobs=j.jobs||[];$('maintJobs').innerHTML=jobs.length?jobs.map(x=>`<div class="row"><div class="grow"><div><span class="mono">${esc(x.id)}</span> ${pill(x.status)}</div><div class="mono">${esc((x.command||'').slice(0,120))}</div><div class="muted">耗时 ${esc(String(x.elapsed_s||'—'))}s · 退出 ${esc(String(x.exit_code??'—'))}</div></div>${x.status==='running'?`<button class="ghost" onclick="stopJob('${esc(x.id)}')">停止</button>`:''}</div>`).join(''):'<div class="empty">暂无后台 Job</div>';$('maintList').innerHTML=(m.reports||[]).map(r=>`<div class="dsf-card" onclick="openMaint(${r.id})"><div class="dsf-top"><span class="chip">${esc(r.kind||'hourly')}</span><span class="muted">${esc(r.created_at)}</span><span class="dsf-open">打开 ›</span></div><div class="dsf-sum">${esc(r.title||'')} — ${esc((r.summary||r.dsf_preview||'').slice(0,140))}</div></div>`).join('')||'<div class="empty">暂无报告</div>';}
async function openMaint(id){openModal(loadingHtml('加载巡检报告…'));try{const r=await api('/api/maintenance/'+id);let skills=[],planned=[],applied=[];try{skills=JSON.parse(r.skills_json||'[]')}catch(e){}try{planned=JSON.parse(r.planned_json||'[]')}catch(e){}try{applied=JSON.parse(r.applied_json||'[]')}catch(e){}openModal(`<h2>${esc(r.title||'巡检报告')}</h2><div class="muted">${esc(r.created_at)}</div><div class="chips">${skills.map(x=>'<span class="chip">'+esc(x)+'</span>').join('')}</div><div class="md">${mdLite(r.dsf_output||r.summary||'')}</div>${planned.length?'<details><summary>计划动作 ('+planned.length+')</summary><pre>'+esc(JSON.stringify(planned,null,2))+'</pre></details>':''}${applied.length?'<details open><summary>实际执行 ('+applied.length+')</summary><pre>'+esc(JSON.stringify(applied,null,2))+'</pre></details>':'<div class="muted">本次只观察/未执行动作</div>'}`);}catch(e){openModal('<h2>巡检报告</h2><div class="empty">'+esc(e.message)+'</div>');}}
async function runMaint(){try{const r=await api('/api/maintenance/run',{method:'POST'});$('maintMsg').textContent=r.message||'已启动';setTimeout(loadMaint,15000);}catch(e){$('maintMsg').textContent='失败：'+e.message;}}
async function stopJob(id){if(!confirm('停止 '+id+' ?'))return;try{await api('/api/jobs/'+encodeURIComponent(id)+'/stop',{method:'POST'});loadMaint();}catch(e){alert('停止失败：'+e.message);}}

let CHAT_SENDING=false;
async function loadChat(){const c=lsGet('q4_chat');if(c)renderChat(c);try{const h=await api('/api/chat/history?session_id=admin');lsSet('q4_chat',h);renderChat(h);}catch(e){if(!c)$('chatBox').innerHTML='<div class="empty">'+esc(e.message)+'</div>';}}
function renderChat(h){$('chatBox').innerHTML=(h.items||[]).map(m=>{let meta={};try{meta=JSON.parse(m.meta||'{}')}catch(e){}return `<div class="msg ${m.role}"><div class="who">${m.role==='user'?'你':'Qwen4 管理员'}</div>${mdLite(m.content)}${reasonHtml(meta.reasoning||'')}</div>`}).join('')||'<div class="empty">开始和管理员对话</div>';$('chatBox').scrollTop=$('chatBox').scrollHeight;}
async function sendChat(){if(CHAT_SENDING)return;const m=$('chatInput').value.trim();if(!m)return;CHAT_SENDING=true;const btn=$('chatSend');btn.disabled=true;btn.textContent='发送中';$('chatInput').value='';const box=$('chatBox');const uid='m'+Date.now();box.insertAdjacentHTML('beforeend',`<div class="msg user"><div class="who">你</div>${mdLite(m)}</div><div class="msg assistant typing" id="${uid}"><div class="who">Qwen4 管理员</div>正在分析…</div>`);box.scrollTop=box.scrollHeight;const ctl=new AbortController();const timer=setTimeout(()=>ctl.abort(),90000);try{const r=await api('/api/chat',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({message:m,session_id:'admin'}),signal:ctl.signal});const el=$(uid);if(el)el.outerHTML=`<div class="msg assistant"><div class="who">Qwen4 管理员</div>${mdLite(r.answer)}${reasonHtml(r.reasoning||'')}</div>`;_memCache.delete('GET /api/chat/history?session_id=admin');localStorage.removeItem('q4_chat');}catch(e){const el=$(uid);const msg=e.name==='AbortError'?'等待超时（90s），可能上游繁忙；请重试或稍后在维护页看状态。':'失败：'+e.message;if(el)el.outerHTML=`<div class="msg assistant">${esc(msg)}</div>`;}finally{clearTimeout(timer);CHAT_SENDING=false;btn.disabled=false;btn.textContent='发送';box.scrollTop=box.scrollHeight;}}

async function loadKeys(){try{const j=await api('/api/keys');const ks=j.data||j.keys||[];$('keyList').innerHTML='<table class="table"><tr><th>名称</th><th>ID</th><th>模型</th><th>RPM</th><th>日请求</th><th>状态</th><th></th></tr>'+ks.map(k=>`<tr><td>${esc(k.name)}</td><td class="mono">${esc(k.id)}</td><td>${esc((k.models||[]).join(','))}</td><td>${k.rpm||''}</td><td>${k.daily||''}</td><td>${k.enabled===false?'<span class="pill bad">revoked</span>':'<span class="pill ok">active</span>'}</td><td><button class="ghost" onclick="revokeKey('${esc(k.id)}')">撤销</button></td></tr>`).join('')+'</table>';}catch(e){$('keyList').innerHTML='<div class="empty">'+esc(e.message)+'</div>';}}
async function createKey(){try{const r=await api('/api/keys',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({name:$('kName').value,models:$('kModels').value,rpm:+$('kRpm').value,daily:+$('kDaily').value,cost:+$('kCost').value})});$('kMsg').innerHTML='已创建，Key 只显示一次：<span class="mono">'+esc(r.key||'')+'</span>';$('kName').value='';loadKeys();}catch(e){$('kMsg').textContent='失败：'+e.message;}}
async function revokeKey(id){if(!confirm('撤销 '+id+'？'))return;try{await api('/api/revoke',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({id})});loadKeys();}catch(e){alert(e.message);}}
setTab('queue');setInterval(()=>{if($('p-queue').classList.contains('on'))loadQueue();},5000);
</script></body></html>"""
