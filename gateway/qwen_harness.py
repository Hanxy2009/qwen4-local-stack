# -*- coding: utf-8 -*-
r"""qwen_harness.py — 给本地 Qwen/DSF 注入本机 ZCode skill / memory 的窄上下文。

不是把 257 个 skill 全塞进 prompt，而是：
1. 索引 SKILL.md frontmatter（name/description）与正文；
2. 按任务关键词（ASCII 词 + 中文 bigram）打分，取 top skill；
3. 只注入 top 1-2 个技能正文（截断）+ top 1-2 条 memory；
4. 无相关命中时返回空串，不增加普通任务开销。

Qwen 没有工具回路，注入的 skill 只作为“知识/步骤参考”，不能执行其中的命令。
"""
from __future__ import annotations

import math
import re
from pathlib import Path
from typing import Optional

SKILLS_DIR = Path(r"C:\Users\WU\.zcode\skills")
PLUGIN_ROOT = Path(r"C:\Users\WU\.zcode\cli\plugins\cache\zcode-plugins-official")
MEM_DIR = Path(r"C:\Users\WU\.zcode\cli\memories\projects\draft-e4653ea7-8ee3-4711-9d87-bd440cd51e2f-72807ea00b8b4ece\memory")

_INDEX: Optional[list[dict]] = None
_MEM: Optional[list[dict]] = None
_DF: dict[str, int] = {}
_N_SKILLS = 0

# 中文任务 → 英文 skill 描述/名称的桥接词。只用于检索，不注入给模型。
SYNONYMS = {
    "调试": ["debug", "bug"],
    "报错": ["error", "bug", "debug"],
    "视频": ["video", "footage", "clip"],
    "剪辑": ["edit", "video", "cut"],
    "表格": ["excel", "spreadsheet", "xlsx", "csv"],
    "统计": ["analyze", "statistics", "data"],
    "封面": ["cover", "poster"],
    "海报": ["poster", "cover", "design"],
    "图片": ["image", "photo", "picture"],
    "照片": ["photo", "image"],
    "语音": ["tts", "voice", "audio", "speech"],
    "配音": ["tts", "voice", "audio"],
    "远程桌面": ["remote", "desktop", "rustdesk"],
    "队列": ["queue", "waiting"],
    "计费": ["cost", "billing", "token", "price"],
    "渲染": ["render", "blender"],
    "动画": ["animation", "animate"],
    "练习题": ["exercise", "quiz", "question"],
    "教学设计": ["instructional", "lesson", "teaching"],
    "游戏": ["game", "rts"],
    "幻灯片": ["ppt", "slide", "presentation"],
    "课件": ["ppt", "slide", "courseware"],
}

STOP_TERMS = {
    "一句", "句话", "一句话", "过程", "任务", "当前", "要求", "使用", "用户", "需要", "可以",
    "支持", "文件", "内容", "问题", "方法", "系统", "数据", "生成", "制作",
    "进行", "一个", "这个", "以及", "相关", "通过", "提供", "根据", "说明",
    "前先", "先找", "找根", "根因", "调试",
}

PROJECT_ALIASES = {
    "warfront": ("warfront", "铁锈", "rts", "战争风云"),
    "msi": ("msi", "台式", "desktop-direct"),
    "qwen4": ("qwen4", "千问"),
    "bailian": ("bailian", "百炼"),
    "k40": ("k40", "redmi", "ares"),
    "wps": ("wps", "金山"),
    "onecloud": ("玩客云", "onecloud", "wky"),
}


def _frontmatter(text: str) -> tuple[dict, str]:
    fm: dict[str, str] = {}
    body = text
    if text.startswith("---"):
        end = text.find("\n---", 3)
        if end != -1:
            block = text[3:end]
            for line in block.splitlines():
                if ":" not in line:
                    continue
                k, v = line.split(":", 1)
                k = k.strip().lower()
                v = v.strip().strip('"').strip("'")
                if k and v:
                    fm[k] = v
            body = text[end + 4:]
    return fm, body


def _terms(text: str) -> set[str]:
    low = (text or "").lower()
    words = re.findall(r"[a-z0-9_]{2,}", low)
    cjk = re.findall(r"[\u4e00-\u9fff]", low)
    bigrams = [cjk[i] + cjk[i + 1] for i in range(len(cjk) - 1)]
    return set(words) | set(bigrams)


def _query_terms(query: str) -> set[str]:
    q = _terms(query)
    for zh, ens in SYNONYMS.items():
        if zh in query:
            q.update(ens)
    return q


def _clean(text: str) -> str:
    """去掉 本地工作站不可读的 I:\\ / MSI 本机路径行，防止模型照抄死路径。"""
    out = []
    for line in (text or "").splitlines():
        if re.search(r"(?i)(?:^|[^A-Za-z])I:\\|C:\\Users\\MSI", line):
            continue
        out.append(line)
    return "\n".join(out)


def _sections(body: str) -> list[tuple[str, str]]:
    parts = re.split(r"(?m)^##\s+", body or "")
    out: list[tuple[str, str]] = []
    for p in parts[1:]:
        lines = p.splitlines()
        if not lines:
            continue
        out.append((lines[0].strip(), "\n".join(lines[1:]).strip()))
    return out


def _excerpt(body: str, q: set[str], max_chars: int = 2000) -> str:
    """优先取命中段落 + 坑表，而不是无脑截前 3KB。"""
    secs = _sections(_clean(body))
    if not secs:
        return _clean(body)[:max_chars]
    scored = []
    for title, text in secs:
        s = 2.0 * len(q & _terms(title)) + 0.5 * len(q & _terms(text[:1200]))
        if any(k in title for k in ("坑", "FAQ", "注意", "限制")):
            s += 1.0
        scored.append((s, title, text))
    scored.sort(key=lambda x: x[0], reverse=True)
    picked = [x for x in scored if x[0] > 0][:2] or scored[:1]
    out = []
    for s, title, text in picked:
        out.append(f"## {title}\n{text}")
    text = "\n\n".join(out)
    if len(text) > max_chars:
        text = text[:max_chars].rsplit("\n", 1)[0] + "\n…（技能段落已截断）"
    return text


def _load_index() -> list[dict]:
    global _INDEX
    if _INDEX is not None:
        return _INDEX
    items: list[dict] = []
    paths = list(SKILLS_DIR.glob("*/SKILL.md"))
    try:
        paths += list(PLUGIN_ROOT.glob("*/*/skills/*/SKILL.md"))
    except Exception:
        pass
    seen: set[str] = set()
    for p in paths:
        try:
            raw = p.read_text(encoding="utf-8", errors="replace")
        except Exception:
            continue
        fm, body = _frontmatter(raw)
        name = (fm.get("name") or p.parent.name).strip()
        if name in seen:
            continue
        seen.add(name)
        desc = (fm.get("description") or "").strip()[:400]
        items.append({
            "name": name, "desc": desc, "body": body,
            "path": str(p),
            "name_terms": _terms(name),
            "desc_terms": _terms(desc),
            "body_terms": _terms(body[:4000]),
        })
    global _DF, _N_SKILLS
    df: dict[str, int] = {}
    for it in items:
        for t in it["name_terms"] | it["desc_terms"] | it["body_terms"]:
            df[t] = df.get(t, 0) + 1
    _DF = df
    _N_SKILLS = len(items)
    _INDEX = items
    return items


def _load_mem() -> list[dict]:
    global _MEM
    if _MEM is not None:
        return _MEM
    items: list[dict] = []
    if MEM_DIR.exists():
        for p in sorted(MEM_DIR.glob("*.md")):
            if p.name == "MEMORY.md":
                continue
            try:
                raw = p.read_text(encoding="utf-8", errors="replace")
            except Exception:
                continue
            fm, body = _frontmatter(raw)
            name = (fm.get("name") or p.stem).strip()
            desc = (fm.get("description") or "").strip()[:400]
            items.append({"name": name, "desc": desc, "body": body,
                          "name_terms": _terms(name), "desc_terms": _terms(desc),
                          "body_terms": _terms(body[:4000])})
    _MEM = items
    return items


def _idf(t: str) -> float:
    if not _N_SKILLS:
        return 1.0
    df = _DF.get(t, 0)
    return max(0.25, math.log(1.0 + _N_SKILLS / (1.0 + df)))


def _strong(q: set[str], item: dict) -> bool:
    hits = q & (item["name_terms"] | item["desc_terms"])
    return any((len(t) >= 3 and t.isascii()) or (len(t) >= 2 and t not in STOP_TERMS)
               for t in hits)


def _project_mismatch(query: str, name: str) -> bool:
    low_q = (query or "").lower()
    low_n = (name or "").lower()
    for prefix, aliases in PROJECT_ALIASES.items():
        if low_n.startswith(prefix):
            return not any(a.lower() in low_q for a in aliases)
    return False


def _score(q: set[str], item: dict) -> float:
    if not q or not _strong(q, item):
        return 0.0
    s = 0.0
    s += 4.0 * sum(_idf(t) for t in (q & item["name_terms"]))
    dh = q & item["desc_terms"]
    s += 1.0 * sum(_idf(t) for t in dh)
    if dh:
        # frontmatter description 自带触发词，命中一个就应进入候选；否则
        # 英文 skill（xlsx/video-editing/systematic-debugging）会被中文 query 漏掉。
        s += 3.0
    s += 0.25 * sum(_idf(t) for t in (q & item["body_terms"]))
    return s


def _score_mem(q: set[str], item: dict) -> float:
    if not q or not _strong(q, item):
        return 0.0
    s = 0.0
    s += 4.0 * len(q & item["name_terms"])
    dh = len(q & item["desc_terms"])
    s += 1.0 * dh
    if dh:
        s += 3.0
    s += 0.25 * len(q & item["body_terms"])
    return s


def context(query: str, max_chars: int = 6000,
            max_skills: int = 2, max_mem: int = 2,
            include_body: bool = True) -> str:
    """按任务检索 skill/memory；无命中返回空串。"""
    q = _query_terms(query)
    if not q:
        return ""
    skills = []
    for it in _load_index():
        s = _score(q, it)
        if _project_mismatch(query, it["name"]):
            s *= 0.25
        if s >= 4.0:
            skills.append((s, it))
    skills.sort(key=lambda x: x[0], reverse=True)
    memories = []
    for it in _load_mem():
        s = _score_mem(q, it)
        if s >= 2.0:
            memories.append((s, it))
    memories.sort(key=lambda x: x[0], reverse=True)
    if not skills and not memories:
        return ""

    head = [
        "## 本机 ZCode 技能/记忆检索（只作参考）",
        "以下内容来自本机技能库/项目记忆，可能包含命令或工具步骤；你不能执行命令、"
        "不能访问文件，只提取与当前任务相关的知识、格式要求和检查项，不要声称已执行。",
        "",
    ]
    skill_lines = []
    for s, it in skills[:max_skills]:
        skill_lines.append(f"- `{it['name']}`（相关度 {s:.1f}）：{it['desc']}")
    mem_lines = []
    if memories:
        mem_lines += ["", "### 相关项目记忆"]
        for s, it in memories[:max_mem]:
            mem_lines.append(f"#### {it['name']}（相关度 {s:.1f}）")
            mem_lines.append(it["body"][:1200].strip())
    body_lines = []
    if skills and include_body:
        top = skills[0][1]
        body_lines = ["", f"### 技能正文：{top['name']}", _excerpt(top["body"], q, 2000)]

    fixed = "\n".join(head + skill_lines + mem_lines)
    budget = max_chars - len(fixed) - 80
    if budget > 200 and body_lines:
        body = "\n".join(body_lines)
        if len(body) > budget:
            body = body[:budget].rsplit("\n", 1)[0] + "\n…（技能正文已截断）"
        out = fixed + "\n" + body
    else:
        out = fixed
    if len(out) > max_chars:
        out = out[:max_chars].rsplit("\n", 1)[0] + "\n…（harness 上下文已截断）"
    return out


def stats() -> dict:
    return {"skills": len(_load_index()), "memories": len(_load_mem())}
