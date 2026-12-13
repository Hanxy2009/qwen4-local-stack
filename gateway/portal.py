# -*- coding: utf-8 -*-
"""portal.py — 公网 Agent Portal (:8097)

- 公网入口 = Tailscale Funnel 8443 → 游戏 node :8092 → /qwen4 反代 → 本服务 :8097
- GET /docs  给陌生环境 agent 的接入文档
- /v1/*      透明代理到 frontdoor:18807（保留 Authorization/流式/错误/请求 ID）
- /v1/admin/* 一律 403（管理页只在 tailnet :10001）
- 不记录请求正文/Authorization
"""
import sys
from pathlib import Path

import httpx
import uvicorn
from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response, StreamingResponse

FRONT = "http://127.0.0.1:18807"
PUBLIC_BASE = "https://wu-<pi-node>.<tailnet>.ts.net:8443/qwen4/v1"
PUBLIC_DOCS = "https://wu-<pi-node>.<tailnet>.ts.net:8443/qwen4/docs"
KEY_PAGE = "https://wu-<pi-node>.<tailnet>.ts.net:10001/"

DOCS = r"""<!doctype html>
<html lang="zh-CN"><head>
<meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Qwen4 Agent Portal · 接入文档</title>
<style>
:root{--bg:#0b0d12;--card:#151922;--card2:#1c2230;--bd:#2a3242;--tx:#e6e9ef;--sec:#9aa4b2;--mut:#8b95a5;--acc:#5b8dee;--ok:#3fb950;--warn:#d29922;--bad:#f85149}
*{box-sizing:border-box}html,body{max-width:100%;overflow-x:hidden}body{margin:0;background:var(--bg);color:var(--tx);font:15px/1.7 -apple-system,"Segoe UI","Microsoft YaHei",sans-serif}
.wrap{max-width:920px;margin:0 auto;padding:28px 18px 80px}
h1{font-size:26px;margin:0 0 6px}h2{font-size:19px;margin:30px 0 10px;border-bottom:1px solid var(--bd);padding-bottom:6px}
h3{font-size:15px;margin:18px 0 6px;color:#cfd6e2}
p,li{color:#c7ced9}.muted{color:var(--sec)}.mut{color:var(--mut);font-size:12.5px}
.card{background:var(--card);border:1px solid var(--bd);border-radius:10px;padding:16px 18px;margin:12px 0}
.k{background:var(--card2);border:1px solid var(--bd);border-radius:6px;padding:2px 6px;font-family:Consolas,monospace;font-size:13px;color:#dbe4f0;word-break:normal;overflow-wrap:anywhere}
pre{background:#0e1219;border:1px solid var(--bd);border-radius:8px;padding:14px;overflow:auto;max-width:100%;font:13px/1.55 Consolas,"Cascadia Mono",monospace;color:#d7e0ee}
code{font-family:Consolas,monospace}
a{color:#7fb0ff}.badge{display:inline-block;padding:1px 8px;border-radius:999px;font-size:12px;margin-left:6px}
.ok{background:rgba(63,185,80,.12);color:var(--ok);border:1px solid rgba(63,185,80,.35)}
.warn{background:rgba(210,153,34,.12);color:var(--warn);border:1px solid rgba(210,153,34,.35)}
.bad{background:rgba(248,81,73,.12);color:var(--bad);border:1px solid rgba(248,81,73,.35)}
table{border-collapse:collapse;width:100%;table-layout:fixed;font-size:13.5px}th,td{border:1px solid var(--bd);padding:7px 9px;text-align:left;overflow-wrap:anywhere}th{background:var(--card2);color:#cfd6e2}
.kv{display:grid;gap:8px}
.kvrow{display:grid;grid-template-columns:88px minmax(0,1fr);gap:8px;align-items:start;border:1px solid var(--bd);border-radius:8px;padding:8px 10px}
.kvl{color:var(--sec);font-size:12px;padding-top:2px}
.kvv{min-width:0}
@media(max-width:700px){.kvrow{grid-template-columns:1fr}pre{white-space:pre-wrap;word-break:normal;overflow-wrap:anywhere}}
</style></head><body><div class="wrap">
<h1>Qwen4 Agent Portal <span class="badge ok">OpenAI 兼容</span></h1>
<p class="muted">把本地 Qwen4（MSI GPU）与 DeepSeek-Flash 封装成标准 <code>/v1/chat/completions</code>。接入只需 <b>Base URL + API Key + 模型名</b> 三项。本页所有结论均在 <b>2026-12-13 实测</b>，未验证的能力会明确标注。</p>

<h2>0. 30 秒选型</h2>
<table>
<tr><th style="width:110px">模型</th><th>后端</th><th>什么时候用</th></tr>
<tr><td><code>auto</code></td><td>DSF 管理员先理解/调度（不写正文）→ Qwen4 执行；1M 上下文上限</td><td><b>默认推荐</b>：要管理员拆分/排队报告/多模型分工</td></tr>
<tr><td><code>qwen4</code></td><td>本地 MSI Qwen4（GPU）</td><td>不想走云端、可接受排队与较慢首包</td></tr>
<tr><td><code>dsf</code></td><td>云端 DeepSeek-Flash</td><td>要固定云端后端、最快</td></tr>
</table>
<p class="mut">别名（等价可用）：<code>qwen4-35b-a3b-ud-iq4_xs</code> = <code>qwen4</code>；<code>deepseek-flash</code> / <code>deepseek</code> / <code>deepseek-v4.1-flash</code> 走 DSF 通道。模型名大小写敏感。</p>

<h2>1. 连接参数（照抄，不要自行改写）</h2>
<div class="kv">
<div class="kvrow"><div class="kvl">Base URL</div><div class="kvv"><code>https://wu-<pi-node>.<tailnet>.ts.net:8443/qwen4/v1</code><br><span class="mut">注意：<b>必须以 /v1 结尾</b>。SDK 的 base_url 也填这一整串；若客户端会自动再拼 /v1，就把结尾的 /v1 去掉。</span></div></div>
<div class="kvrow"><div class="kvl">API Key</div><div class="kvv"><code>q4o-...</code>（管理员发放，明文只显示一次）</div></div>
<div class="kvrow"><div class="kvl">模型</div><div class="kvv"><code>auto</code> / <code>qwen4</code> / <code>dsf</code></div></div>
<div class="kvrow"><div class="kvl">鉴权</div><div class="kvv"><code>Authorization: Bearer &lt;key&gt;</code></div></div>
</div>

<h2>2. 最小验证</h2>
<h3>Windows（Git Bash / CMD / PowerShell 通用写法）</h3>
<pre>curl.exe https://wu-<pi-node>.<tailnet>.ts.net:8443/qwen4/v1/chat/completions ^
  -H "Authorization: Bearer q4o-..." ^
  -H "Content-Type: application/json" ^
  -d @req.json</pre>
<p><b>坑 1</b>：PowerShell 里 <code>curl</code> 是 <code>Invoke-WebRequest</code> 的别名，必须写 <code>curl.exe</code>。<br>
<b>坑 2</b>：中文请求体不要直接塞命令行——写 <code>req.json</code>（UTF-8 无 BOM）再 <code>-d @req.json</code>，否则 Windows 可能转成 GBK 导致 400。</p>
<pre>{"model":"auto","messages":[{"role":"user","content":"只回复 OK"}],"max_tokens":1024}</pre>

<h3>macOS / Linux</h3>
<pre>curl https://wu-<pi-node>.<tailnet>.ts.net:8443/qwen4/v1/chat/completions \
  -H "Authorization: Bearer q4o-..." \
  -H "Content-Type: application/json" \
  -d '{"model":"auto","messages":[{"role":"user","content":"只回复 OK"}],"max_tokens":1024}'</pre>

<h2>3. 参数与预算（最容易踩的坑）</h2>
<table>
<tr><th style="width:130px">参数</th><th>规则</th></tr>
<tr><td><code>max_tokens</code></td><td><b>qwen4 ≥ 1024，dsf/auto ≥ 2048</b>。三个模型都是 thinking 模型，reasoning token 计入 <code>max_tokens</code>；给 64/128 会出现 <b>content 为空但 completion_tokens &gt; 0</b>，客户端容易误判“模型没回答”。</td></tr>
<tr><td><code>reasoning_effort</code></td><td>可选，<code>low|medium|high</code>；2026-12-13 实测可被接受（不传则用后端默认）。</td></tr>
<tr><td><code>stream</code></td><td>支持，公网 8443 与本地入口一致：<code>text/event-stream</code> + chunked 逐帧透传，含 <code>tool_calls</code> 分片；见 §7。</td></tr>
<tr><td><code>tools</code></td><td>支持 function calling；返回可能是 <code>content:null</code> + <code>tool_calls</code>，属正常。</td></tr>
<tr><td>图片/音频/PDF</td><td><b>不支持</b>（纯文本）。</td></tr>
</table>
<p class="mut">响应头会带 <code>X-Request-Id</code>（报障必带）、<code>X-Model</code>（实际后端模型）、<code>X-Adapter</code>。<code>usage.completion_tokens</code> 含 reasoning。</p>

<h2>4. OpenAI SDK</h2>
<h3>Python</h3>
<pre>from openai import OpenAI
client = OpenAI(base_url="https://wu-<pi-node>.<tailnet>.ts.net:8443/qwen4/v1", api_key="q4o-...")
r = client.chat.completions.create(model="auto", messages=[{"role":"user","content":"你好"}], max_tokens=2048)
print(r.choices[0].message.content)</pre>
<h3>Node.js</h3>
<pre>import OpenAI from "openai";
const client = new OpenAI({ baseURL: "https://wu-<pi-node>.<tailnet>.ts.net:8443/qwen4/v1", apiKey: process.env.QWEN4_API_KEY });
const r = await client.chat.completions.create({ model: "auto", messages: [{ role: "user", content: "你好" }], max_tokens: 2048 });
console.log(r.choices[0].message.content);</pre>

<h2>5. 常见 Agent 客户端</h2>
<div class="card">
<p><b>Cline / Roo Code</b>：API Provider = OpenAI Compatible；Base URL 填 <code>.../qwen4/v1</code>；Model ID 填 <code>auto</code>。</p>
<p><b>Continue</b>：<code>provider: openai</code>、<code>model: auto</code>、<code>apiBase: .../qwen4/v1</code>、<code>defaultCompletionOptions.maxTokens: 2048</code>。</p>
<p><b>Aider</b>：<code>OPENAI_API_BASE=.../qwen4/v1</code>、<code>OPENAI_API_KEY=q4o-...</code>、<code>--model openai/auto</code>。</p>
<p><b>Cursor / 其他</b>：Override Base URL 填到 <code>/v1</code>，模型名 <code>auto</code>。</p>
</div>

<h2>6. 上下文与并发</h2>
<ul>
<li>上下文 <b>128K</b> 硬上限；超了返回 <b>413 context_too_large</b>，服务端<b>不会自动截断</b>——客户端要先裁剪/摘要历史。</li>
<li><code>qwen4</code> 是单车道本地推理，可能排队变慢；交互式建议 <code>auto</code> 或 <code>dsf</code>。</li>
<li><b>多步工具长任务</b>（读多文件/改代码/跑命令）建议直接用 <code>qwen4</code>：auto 多一段 DSF 规划（非流式，最长 180s），长思考任务下总时延更高；auto 的 worker 段 read 上限 900s，超时返回结构化 <code>auto_timeout</code>（带 phase）。</li>
<li>同一 key 并发过高会 429；按 <code>Retry-After</code> 退避。</li>
</ul>

<h2>7. 流式（公网已支持）</h2>
<div class="card">
<p><span class="badge ok">公网 8443 支持</span> <code>stream:true</code> 经 Funnel 8443 → 游戏 node <code>:8092</code> → <code>/qwen4</code> 反代 → portal 全程纯管道：保留 <code>text/event-stream</code> 与 <code>Transfer-Encoding: chunked</code>，不设 <code>Content-Length</code>、不压缩、不缓冲。</p>
<p>每帧是标准 OpenAI chunk；带 <code>tools</code> 时 <code>tool_calls</code> 会分片返回。用 <code>curl -N</code>（或 <code>--no-buffer</code>）可看到逐帧 <code>data:</code>：</p>
<pre>curl -N https://wu-<pi-node>.<tailnet>.ts.net:8443/qwen4/v1/chat/completions \
  -H "Authorization: Bearer q4o-..." \
  -H "Content-Type: application/json" \
  -d '{"model":"qwen4","messages":[{"role":"user","content":"只回复 OK"}],"max_tokens":1024,"stream":true}'</pre>
<p>兼容性：客户端必须按 SSE 逐帧解析；服务端已过滤 qwen4api 末尾的非标准统计帧，只发送含 <code>choices</code>/<code>error</code> 的 OpenAI 帧与 <code>[DONE]</code>。<code>auto</code> 在 DSF 规划/排队/worker 等首 token 期间每 5 秒发一帧 <code>: keep-alive</code> SSE 注释，避免客户端约 20 秒无数据超时断开；注释帧可被标准 SSE 客户端忽略。</p>
</div>

<h2>8. 错误码与排查顺序</h2>
<table>
<tr><th style="width:90px">HTTP</th><th>含义 / 处理</th></tr>
<tr><td>401</td><td>key 缺失/无效/被 revoke → 换 key</td></tr>
<tr><td>403</td><td>该 key 未授权此模型 → 让管理员把 <code>qwen4,dsf</code>（auto 需要两者）加进 key scope</td></tr>
<tr><td>413</td><td>上下文超限；body 必带 <code>code</code>（<code>context_too_large</code>/<code>request_too_large</code>）与 <code>param</code>。qwen4/auto 超过 128K 的 prompt 会经 qwen4api <code>compress:auto</code> 折叠压缩（实测 300K→72K、1M→73K）；契约上限 <b>1M tokens</b>（<code>auto</code>），请求 body 上限 <b>8MB</b>。仍建议子代理显式 <code>qwen4</code>、单请求 prompt &lt;110K tokens（免压缩、质量最好）。</td></tr>
<tr><td>429</td><td>限速/日配额/上游忙 → 按 <code>Retry-After</code> 等待；日配额次日 0 点重置</td></tr>
<tr><td>502</td><td>公网入口/上游异常；先 <code>GET /qwen4/health</code>，再用带 <code>X-Request-Id</code> 的请求复现</td></tr>
<tr><td>503/504</td><td>backend_unavailable / upstream_timeout → 稍后重试；<code>auto</code> 先由 DSF 理解/排队，再由 Qwen4 执行，不是 DSF 直接写正文。</td></tr>
</table>
<p><b>排查顺序</b>：<code>GET /qwen4/health</code> → <code>GET /qwen4/v1/models</code> → 单条非流式 chat → 仍失败带 <code>X-Request-Id</code> 找管理员。</p>
<p class="mut"><code>/qwen4/health</code> 现含 <code>adapters.*.max_context</code>、<code>last_413</code>（时间/rid/code/pt_est）与 <code>queue_depth</code>；120K prompt 实测 qwen4 返回 200，<code>qwen4api.context</code> 显示 120090→72175（compressed=true）。</p>

<h2>9. 用量与模型列表</h2>
<pre>curl.exe "https://wu-<pi-node>.<tailnet>.ts.net:8443/qwen4/v1/usage?day=YYYY-MM-DD" -H "Authorization: Bearer q4o-..."
curl.exe https://wu-<pi-node>.<tailnet>.ts.net:8443/qwen4/v1/models -H "Authorization: Bearer q4o-..."</pre>
<p class="mut">健康检查：<code>GET https://wu-<pi-node>.<tailnet>.ts.net:8443/qwen4/health</code>（免鉴权）。</p>

<h2>10. 管理员：发 Key</h2>
<p>手机连 Tailscale 后打开 <code>https://wu-<pi-node>.<tailnet>.ts.net:10001/</code>，新建 key（建议模型 <code>qwen4,dsf</code>，rpm 60、日 1000、日成本 20 元），明文只显示一次；把<b>本页网址 + key</b> 发给对方即可。公网 8443 只暴露 <code>/qwen4/docs</code> 与 <code>/qwen4/v1</code>，不暴露 admin。</p>

<h2>11. 变更记录</h2>
<ul>
<li><b>2026-12-13（晚）</b>：公网 8443 流式打通——8092 反代 SSE 纯管道、去 <code>Content-Length</code>/压缩/缓冲；frontdoor 过滤 qwen4api 非标准统计帧，修复 ZCode <code>TerminalStreamChunkError</code>；auto 每 5s 发 <code>: keep-alive</code>，修复约 20s 空转断连。</li>
<li><b>2026-12-13（夜）</b>：auto planner read timeout 75s→180s（DSF 非流式长思考超 75s 曾报 ReadTimeout）；auto 流式超时/异常改为结构化错误帧（<code>upstream_timeout</code>/<code>auto_timeout</code>，带 request_id 与 phase=planner|worker）。</li>
<li><b>2026-12-13</b>：实测补全——模型别名、tool_calls 可用、reasoning_effort 可传、max_tokens 下限、Windows <code>curl.exe</code>/UTF-8 坑、413 不截断、排查顺序。</li>
<li>2026-12-12：首版（P0）。</li>
</ul>
<p class="mut">Qwen4 Agent Portal · P0 · 后端 frontdoor :18807 / qwen4api :18805 / MSI Qwen4 · 文档更新 2026-12-13</p>
</div></body></html>
"""

def _wbr(u):
    return u.replace("/", "/<wbr>").replace(":", ":<wbr>")

DOCS = (DOCS.replace("__PUBLIC_BASE__", _wbr(PUBLIC_BASE))
            .replace("__PUBLIC_DOCS__", _wbr(PUBLIC_DOCS))
            .replace("__KEY_PAGE__", KEY_PAGE))

app = FastAPI(title="Qwen4 Agent Portal", docs_url=None, redoc_url=None, openapi_url=None)


@app.get("/")
async def root():
    return RedirectResponse("docs")


@app.get("/docs", response_class=HTMLResponse)
async def docs():
    return HTMLResponse(DOCS)


@app.get("/health")
async def health():
    try:
        async with httpx.AsyncClient(timeout=5) as c:
            r = await c.get(FRONT + "/health")
        fd = r.json() if r.headers.get("content-type", "").startswith("application/json") else {"frontdoor": r.text}
        return {**fd, "portal": "up", "status": r.status_code}
    except Exception as e:
        return {"portal": "up", "frontdoor": "down", "error": repr(e)[:160]}


@app.api_route("/v1/{path:path}", methods=["GET", "POST", "PUT", "DELETE", "OPTIONS"])
async def proxy(path: str, request: Request):
    if path.startswith("admin") or path == "admin":
        return HTMLResponse('{"error":{"message":"admin is tailnet-only","type":"insufficient_scope","code":"forbidden"}}',
                            status_code=403, media_type="application/json")
    if request.method == "OPTIONS":
        return HTMLResponse("", status_code=204, headers={
            "Access-Control-Allow-Origin": "*",
            "Access-Control-Allow-Headers": "Authorization, Content-Type",
            "Access-Control-Allow-Methods": "GET, POST, OPTIONS",
        })
    headers = {k: v for k, v in request.headers.items()
               if k.lower() not in ("host", "content-length", "connection")}
    body = await request.body()
    url = FRONT + "/v1/" + path
    client = httpx.AsyncClient(timeout=httpx.Timeout(900.0, connect=10.0))
    try:
        req = client.build_request(request.method, url, headers=headers, content=body)
        resp = await client.send(req, stream=True)
    except Exception as e:
        await client.aclose()
        return HTMLResponse(
            '{"error":{"message":"portal upstream error: %s","type":"backend_unavailable","code":"backend_unavailable"}}'
            % repr(e)[:120].replace('"', "'"), status_code=503, media_type="application/json")
    out_headers = {k: v for k, v in resp.headers.items()
                   if k.lower() not in ("content-length", "content-encoding", "transfer-encoding", "connection")}
    out_headers["Access-Control-Allow-Origin"] = "*"

    # 非流式：整段缓冲并显式 Content-Length，避免上游 uvicorn 的 chunked 响应触发
    # Node/undici 的 Parser.finish 断言（2026-12-13 实测：403+chunked 会导致宿主 agent 进程崩溃）
    if b'"stream":true' not in body.replace(b' ', b''):
        try:
            content = await resp.aread()
        finally:
            await resp.aclose()
            await client.aclose()
        return Response(content=content, status_code=resp.status_code,
                        headers=out_headers, media_type=resp.headers.get("content-type"))

    async def gen():
        try:
            async for chunk in resp.aiter_raw():
                yield chunk
        finally:
            await resp.aclose()
            await client.aclose()

    return StreamingResponse(gen(), status_code=resp.status_code,
                             headers=out_headers,
                             media_type=resp.headers.get("content-type"))


def main():
    port = 8097
    for i, a in enumerate(sys.argv):
        if a == "--port" and i + 1 < len(sys.argv):
            port = int(sys.argv[i + 1])
    uvicorn.run(app, host="127.0.0.1", port=port, log_level="info")


if __name__ == "__main__":
    main()
