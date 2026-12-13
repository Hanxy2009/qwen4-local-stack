# -*- coding: utf-8 -*-
r"""qwen_tools.py — Qwen4 受控工具网关（P1 / 管理员共用）。

原则：
- 只读工作区（默认 <home>\.zcode\workspace），拒绝密钥/配置文件；
- 只运行白名单命令（tsc / vitest / py_compile / git status|diff），shell=False；
- 长命令用 job_start 后台跑，job_status 取尾部输出，避免在 Qwen 回合里 sleep；
- 所有输出截断，所有拒绝都返回结构化 error，不静默。
"""
from __future__ import annotations

import json
import os
import re
import shlex
import shutil
import subprocess
import threading
import time
import uuid
from pathlib import Path
from typing import Any

ROOT_DEFAULT = r"<home>\.zcode\workspace"
JOBS_DIR = Path(os.environ.get("QWEN_JOBS_DIR", r"<home>\bin\qwen4api\qwen_jobs"))
THERMAL_GUARD = Path(os.environ.get("QWEN_THERMAL_GUARD", r"<home>\bin\qwen4api\qwen_thermal_guard.json"))
MAX_READ = 8192
MAX_OUTPUT = 8192
SECRET_NAMES = {".env", "admin.key", "default.key.txt", "keys.json",
                "provider_config.json", "id_rsa", ".selftest_key"}

_JOBS: dict[str, dict] = {}
_JOBS_LOCK = threading.Lock()


def _roots() -> list[Path]:
    raw = os.environ.get("P1_TOOL_ROOTS", ROOT_DEFAULT)
    out = []
    for x in raw.split(os.pathsep):
        if x.strip():
            try:
                out.append(Path(x.strip()).resolve())
            except Exception:
                pass
    return out


def _is_secret(p: Path) -> bool:
    n = p.name.lower()
    if n in SECRET_NAMES or n.endswith((".key", ".pem")):
        return True
    return any(k in n for k in ("secret", "credential", "passwd", "password"))


def _resolve(path: str) -> Path:
    p = Path(str(path or "")).expanduser()
    if not p.is_absolute():
        roots = _roots()
        p = (roots[0] if roots else Path.cwd()) / p
    p = p.resolve()
    if _is_secret(p):
        raise PermissionError("secret-like path is blocked")
    roots = _roots()
    for r in roots:
        try:
            if os.path.commonpath([str(p), str(r)]).casefold() == str(r).casefold():
                return p
        except Exception:
            continue
    raise PermissionError("path outside allowed roots")


def _truncate(s: str, n: int = MAX_OUTPUT) -> str:
    s = s or ""
    return s if len(s) <= n else s[:n] + f"\n…（截断，共 {len(s)} 字符）"


def read_file(path: str, max_bytes: int = 131072) -> dict:
    p = _resolve(path)
    if not p.is_file():
        raise FileNotFoundError(str(p))
    data = p.read_bytes()[:max(1, min(int(max_bytes), 262144))]
    if b"\x00" in data:
        raise ValueError("binary file is not supported")
    return {"path": str(p), "text": _truncate(data.decode("utf-8", errors="replace"))}


def list_dir(path: str = ".", limit: int = 200) -> dict:
    p = _resolve(path)
    if not p.is_dir():
        raise NotADirectoryError(str(p))
    items = []
    for x in sorted(p.iterdir(), key=lambda z: z.name.lower())[:max(1, min(int(limit), 500))]:
        try:
            st = x.stat()
            items.append({"name": x.name, "dir": x.is_dir(), "size": st.st_size})
        except Exception:
            items.append({"name": x.name, "dir": x.is_dir(), "size": None})
    return {"path": str(p), "items": items}


def grep(pattern: str, path: str = ".", glob: str = "*.md", limit: int = 50) -> dict:
    p = _resolve(path)
    rx = re.compile(pattern)
    files = [p] if p.is_file() else [x for x in p.rglob(glob) if x.is_file()]
    hits = []
    for f in files:
        try:
            if _is_secret(f) or f.stat().st_size > 2_000_000:
                continue
            for i, line in enumerate(f.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
                if rx.search(line):
                    hits.append({"path": str(f), "line": i, "text": line[:500]})
                    if len(hits) >= max(1, min(int(limit), 200)):
                        return {"pattern": pattern, "hits": hits, "truncated": True}
        except Exception:
            continue
    return {"pattern": pattern, "hits": hits, "truncated": False}


def _argv(command: str) -> list[str]:
    if not isinstance(command, str) or not command.strip():
        raise ValueError("empty command")
    argv = shlex.split(command, posix=False)
    if not argv:
        raise ValueError("empty command")
    if any(re.search(r"[&|<>^;\r\n]", str(x)) for x in argv):
        raise PermissionError("shell metacharacters are not allowed")
    exe = Path(argv[0]).name.lower()
    if exe == "npx" and len(argv) >= 2 and argv[1].lower() in ("tsc", "vitest"):
        return [str(x).strip('"') for x in argv]
    if exe == "python" and len(argv) >= 3 and argv[1] == "-m" and argv[2] == "py_compile":
        return [str(x).strip('"') for x in argv]
    if exe == "git" and len(argv) >= 2 and argv[1].lower() in ("status", "diff", "log", "show"):
        return [str(x).strip('"') for x in argv]
    raise PermissionError("command not in whitelist")


def _exec_argv(argv: list[str]) -> list[str]:
    """Windows 的 npx 是 .cmd，CreateProcess 不能直接执行；只对白名单
    命令用 cmd /d /s /c，且前面已拒绝 shell 元字符。"""
    exe = shutil.which(argv[0])
    if not exe:
        raise FileNotFoundError(argv[0])
    if exe.lower().endswith((".cmd", ".bat")):
        # npx.CMD 只是包装；直接走 node + npx-cli.js，避免 cmd.exe 的引号/注入面。
        base = Path(exe).parent
        js = base / "node_modules" / "npm" / "bin" / "npx-cli.js"
        node = base / "node.exe"
        if argv[0].lower() == "npx" and js.exists() and node.exists():
            return [str(node), str(js)] + argv[1:]
        raise PermissionError("cmd wrapper is not supported for this command")
    return [exe] + argv[1:]


def _cwd(cwd: str) -> Path:
    p = _resolve(cwd or ".")
    if not p.is_dir():
        raise NotADirectoryError(str(p))
    return p


def run_command(command: str, cwd: str = ".", timeout_s: int = 30) -> dict:
    g = thermal_guard()
    if g.get("active"):
        timeout_s = min(int(timeout_s), 15)
    argv = _exec_argv(_argv(command))
    work = _cwd(cwd)
    t0 = time.time()
    try:
        cp = subprocess.run(argv, cwd=str(work), capture_output=True, text=True,
                            encoding="utf-8", errors="replace",
                            timeout=max(1, min(int(timeout_s), 120)), shell=False)
    except subprocess.TimeoutExpired as e:
        return {"ok": False, "error": "timeout", "stdout": _truncate(e.stdout or ""),
                "stderr": _truncate(e.stderr or ""), "ms": round((time.time() - t0) * 1000)}
    return {"ok": cp.returncode == 0, "exit_code": cp.returncode,
            "stdout": _truncate(cp.stdout), "stderr": _truncate(cp.stderr),
            "ms": round((time.time() - t0) * 1000)}


def _status_path(job_id: str) -> Path:
    return JOBS_DIR / f"{job_id}.json"


def _write_status(job_id: str, st: dict) -> None:
    JOBS_DIR.mkdir(parents=True, exist_ok=True)
    p = _status_path(job_id)
    tmp = p.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(st, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, p)


def thermal_guard() -> dict:
    """高温/降频保护：hourly_ops 写 guard，job_start/长命令读 guard。"""
    try:
        g = json.loads(THERMAL_GUARD.read_text(encoding="utf-8"))
        if g.get("active") and float(g.get("until_ts", 0)) > time.time():
            return g
    except Exception:
        pass
    return {"active": False}


def _monitor(job_id: str, proc: subprocess.Popen, started: float, timeout_s: int) -> None:
    while True:
        rc = proc.poll()
        st = _JOBS.get(job_id, {})
        st.update({"id": job_id, "status": "done" if rc is not None else "running",
                   "exit_code": rc, "updated_at": time.strftime("%F %T"),
                   "elapsed_s": round(time.time() - started, 1)})
        _JOBS[job_id] = st
        _write_status(job_id, st)
        if rc is not None:
            return
        if time.time() - started > max(30, int(timeout_s)):
            try:
                proc.kill()
                st.update({"status": "timeout", "exit_code": -1,
                           "error": f"exceeded {timeout_s}s"})
                _JOBS[job_id] = st
                _write_status(job_id, st)
            except Exception:
                pass
            return
        time.sleep(1)


def job_start(command: str, cwd: str = ".", timeout_s: int = 600) -> dict:
    g = thermal_guard()
    if g.get("active"):
        raise RuntimeError(
            f"thermal_guard_active until {g.get('until', '?')} "
            f"(temp={g.get('temp_c')}C sm={g.get('sm_mhz')}MHz); "
            "split the task or use short run_command")
    raw_argv = _argv(command)
    argv = _exec_argv(raw_argv)
    work = _cwd(cwd)
    JOBS_DIR.mkdir(parents=True, exist_ok=True)
    job_id = "job_" + uuid.uuid4().hex[:12]
    log = JOBS_DIR / f"{job_id}.log"
    f = open(log, "wb")
    proc = subprocess.Popen(argv, cwd=str(work), stdout=f, stderr=subprocess.STDOUT,
                            shell=False, creationflags=getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0))
    started = time.time()
    st = {"id": job_id, "status": "running", "command": command, "argv": argv,
          "cwd": str(work), "pid": proc.pid, "started_at": time.strftime("%F %T"),
          "log": str(log), "timeout_s": int(timeout_s)}
    _JOBS[job_id] = st
    _write_status(job_id, st)
    threading.Thread(target=_monitor, args=(job_id, proc, started, int(timeout_s)),
                     daemon=True).start()
    return {"ok": True, "job_id": job_id, "pid": proc.pid, "log": str(log),
            "status": "running"}


def job_status(job_id: str, tail: int = 4000) -> dict:
    st = _JOBS.get(job_id)
    if not st:
        p = _status_path(job_id)
        if p.exists():
            try:
                st = json.loads(p.read_text(encoding="utf-8"))
            except Exception:
                st = None
    if not st:
        return {"ok": False, "error": "job not found", "job_id": job_id}
    out = dict(st)
    try:
        data = Path(st["log"]).read_bytes()
        out["output_tail"] = _truncate(data.decode("utf-8", errors="replace")[-int(tail):], int(tail))
    except Exception as e:
        out["output_tail"] = f"(log read failed: {type(e).__name__})"
    return {"ok": True, **out}


def job_list(limit: int = 20) -> dict:
    JOBS_DIR.mkdir(parents=True, exist_ok=True)
    rows = []
    for p in sorted(JOBS_DIR.glob("job_*.json"), key=lambda x: x.stat().st_mtime, reverse=True)[:max(1, min(int(limit), 100))]:
        try:
            rows.append(json.loads(p.read_text(encoding="utf-8")))
        except Exception:
            continue
    return {"jobs": rows, "dir": str(JOBS_DIR)}


def job_history(days: int = 7, limit: int = 500) -> dict:
    """近 N 天 job 结果汇总（给维护 7 天分析用）。"""
    cutoff = time.time() - max(1, int(days)) * 86400
    by_status: dict[str, int] = {}
    fails = []
    total = 0
    for p in JOBS_DIR.glob("job_*.json"):
        try:
            d = json.loads(p.read_text(encoding="utf-8"))
            ts = time.mktime(time.strptime(d.get("started_at", ""), "%Y-%m-%d %H:%M:%S"))
        except Exception:
            continue
        if ts < cutoff:
            continue
        total += 1
        st = d.get("status") or "unknown"
        by_status[st] = by_status.get(st, 0) + 1
        if st in ("failed", "timeout", "killed") and len(fails) < 20:
            fails.append({"id": d.get("id"), "status": st, "command": (d.get("command") or "")[:120],
                          "exit_code": d.get("exit_code"), "elapsed_s": d.get("elapsed_s")})
    return {"days": int(days), "total": total, "by_status": by_status, "failures": fails}


def job_wait(job_id: str, timeout_s: int = 300, poll_s: float = 2.0) -> dict:
    """等待后台 job；P1 用 to_thread 调用，等待期间 Qwen 槽位可被其他任务使用。"""
    import time as _t
    deadline = _t.time() + max(1, min(int(timeout_s), 3600))
    while True:
        st = job_status(job_id)
        if not st.get("ok"):
            return st
        if st.get("status") in ("done", "failed", "killed", "timeout"):
            return st
        if _t.time() >= deadline:
            st["wait_timeout"] = True
            return st
        _t.sleep(max(0.2, min(float(poll_s), 10.0)))


def job_stop(job_id: str) -> dict:
    st = _JOBS.get(job_id)
    if not st:
        p = _status_path(job_id)
        if p.exists():
            try:
                st = json.loads(p.read_text(encoding="utf-8"))
            except Exception:
                st = None
    if not st:
        return {"ok": False, "error": "job not found"}
    pid = st.get("pid")
    try:
        subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True, shell=False)
        st.update({"status": "killed", "updated_at": time.strftime("%F %T")})
        _JOBS[job_id] = st
        _write_status(job_id, st)
        return {"ok": True, "job_id": job_id, "status": "killed"}
    except Exception as e:
        return {"ok": False, "error": f"{type(e).__name__}: {e}"}


def execute(name: str, args: dict | None) -> str:
    args = args or {}
    try:
        if name == "read_file":
            return json.dumps({"ok": True, **read_file(args.get("path", ""), args.get("max_bytes", 131072))},
                              ensure_ascii=False)
        if name == "list_dir":
            return json.dumps({"ok": True, **list_dir(args.get("path", "."), args.get("limit", 200))},
                              ensure_ascii=False)
        if name == "grep":
            return json.dumps({"ok": True, **grep(args.get("pattern", ""), args.get("path", "."),
                                                  args.get("glob", "*.md"), args.get("limit", 50))},
                              ensure_ascii=False)
        if name == "run_command":
            return json.dumps({"ok": True, **run_command(args.get("command", ""), args.get("cwd", "."),
                                                         args.get("timeout_s", 30))}, ensure_ascii=False)
        if name == "job_start":
            return json.dumps({"ok": True, **job_start(args.get("command", ""), args.get("cwd", "."),
                                                       args.get("timeout_s", 600))}, ensure_ascii=False)
        if name == "job_status":
            return json.dumps(job_status(args.get("job_id", ""), args.get("tail", 4000)), ensure_ascii=False)
        if name == "job_list":
            return json.dumps(job_list(args.get("limit", 20)), ensure_ascii=False)
        return json.dumps({"ok": False, "error": f"unknown tool: {name}"}, ensure_ascii=False)
    except Exception as e:
        return json.dumps({"ok": False, "error": f"{type(e).__name__}: {e}"}, ensure_ascii=False)


TOOL_DEFS = [
    {"type": "function", "function": {
        "name": "read_file", "description": "读取工作区内的文本文件（只读，自动截断）",
        "parameters": {"type": "object", "properties": {
            "path": {"type": "string"}, "max_bytes": {"type": "integer"}}, "required": ["path"]}}},
    {"type": "function", "function": {
        "name": "list_dir", "description": "列出工作区内目录（只读）",
        "parameters": {"type": "object", "properties": {
            "path": {"type": "string"}, "limit": {"type": "integer"}}, "required": []}}},
    {"type": "function", "function": {
        "name": "grep", "description": "在工作区内按正则搜索文本文件（只读）",
        "parameters": {"type": "object", "properties": {
            "pattern": {"type": "string"}, "path": {"type": "string"},
            "glob": {"type": "string"}, "limit": {"type": "integer"}}, "required": ["pattern"]}}},
    {"type": "function", "function": {
        "name": "run_command", "description": "运行白名单短命令：npx tsc、npx vitest、python -m py_compile、git status/diff；禁止 shell",
        "parameters": {"type": "object", "properties": {
            "command": {"type": "string"}, "cwd": {"type": "string"},
            "timeout_s": {"type": "integer"}}, "required": ["command"]}}},
    {"type": "function", "function": {
        "name": "job_start", "description": "启动白名单长命令（后台），立即返回 job_id；不要用 sleep 等待",
        "parameters": {"type": "object", "properties": {
            "command": {"type": "string"}, "cwd": {"type": "string"},
            "timeout_s": {"type": "integer"}}, "required": ["command"]}}},
    {"type": "function", "function": {
        "name": "job_status", "description": "查询后台 job 状态与输出尾部",
        "parameters": {"type": "object", "properties": {
            "job_id": {"type": "string"}, "tail": {"type": "integer"}}, "required": ["job_id"]}}},
    {"type": "function", "function": {
        "name": "job_list", "description": "列出最近后台 job",
        "parameters": {"type": "object", "properties": {
            "limit": {"type": "integer"}}, "required": []}}},
]

# worker 侧不暴露 job_status/job_list，避免模型在长命令上轮询；job_start 后由 P1 自动等待。
WORKER_TOOL_DEFS = [x for x in TOOL_DEFS
                    if x["function"]["name"] not in ("job_status", "job_list")]
