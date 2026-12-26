"""senior-advisor: ask a stronger model on a clean context, behind a cheap Jev gate.

Idea (17.12.2026, брат-сесія): коли агент не знає, як вчинити, — спитати сильнішу модель
одним простим текстовим запитом (без інструментів, без історії): чистому контексту
відповідати легше, а токенів мало. Це не другий агент і не заміна сесії — лише порада.

Чим відрізняється від каталогових (catalog/advisor, hermes-advisor, advanced-delegation):
- гейт — Jev на тому ж ключі OpenCode Go (jev-1.14, ~$0.00002/виклик), без TypeSafe-ключа;
- сильна модель — параметр середовища (SENIOR_MODEL; дефолт deepseek-v4-pro), теж на Go:
  нуль готівки понад флетовий план, а не Opus/інший платний провайдер;
- відповідь повертається як результат тула (працює на Discord/кроні/CLI — не тільки CLI);
- JSONL-журнал /opt/data/logs/senior.jsonl: гейт, модель, usage, cost — видно, чи рятує.

Fail-open: якщо Jev не відповів (мережа/ключ) — сильну модель усе одно питаємо; якщо
вона не відповіла — повертаємо помилку, тур не ламаємо.
"""
from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.request

DEFAULT_BASE = "https://opencode.ai/zen/go/v1"
DEFAULT_MODEL = "deepseek-v4-pro"
DEFAULT_JEV_URL = "https://opencode.ai/inference/go/systemone/v1/systemone"
DEFAULT_JEV_MODEL = "jev-1.14"
DEFAULT_THRESHOLD = 0.35
UA = "hermes-agent-senior/1.0 (pragmatrans)"
MAX_BRIEF_CHARS = 12000

# Питання гейту: просимо в Jev саме «чи варте це синьйора», а не «чи це добре».
GATE_QUESTION = (
    "Чи це справді питання, де потрібна сильніша модель: неоднозначний вибір із "
    "компромісами, висока ставка або глухий кут — а не тривіальне чи фактологічне "
    "питання, з яким упорається звичайна модель?"
)

SYSTEM_PROMPT = (
    "You are a senior advisor consulted by an autonomous agent. You see ONLY the brief "
    "below: no tools, no files, no conversation, no earlier turns. Answer the QUESTION "
    "directly and concisely: (1) your recommendation/verdict; (2) the 2-4 decisive reasons; "
    "(3) the concrete next step, or exactly which fact is missing instead of guessing. "
    "Do not restate the brief. Reply in the same language as the question."
)

ASK_SENIOR = {
    "name": "ask_senior",
    "description": (
        "Ask a stronger model (default deepseek-v4-pro, clean context, no tools) for advice on "
        "a hard decision or dead end. Call ONLY when you are genuinely unsure or stuck on a "
        "non-trivial matter after trying your own reasoning and the local tools (search_files, "
        "notes_search, terminal): design trade-offs, ambiguous failures, high-stakes choices. "
        "Do NOT call for simple lookups or facts that live in files. The senior sees ONLY the "
        "question and facts you pass — no chat, no files, no tools — so make the brief "
        "self-contained (what you tried, exact errors/paths, constraints, options). One call "
        "per problem; a cheap Jev gate may decline and tell you to answer yourself."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "question": {
                "type": "string",
                "description": (
                    "One self-contained question: what exactly you need decided or solved, "
                    "with the options and trade-offs you see."
                ),
            },
            "facts": {
                "type": "string",
                "description": (
                    "Compact facts brief: what you already tried, exact error text, paths, "
                    "constraints. The senior model cannot read files or the conversation."
                ),
            },
        },
        "required": ["question", "facts"],
    },
}


def _env(name: str, default: str = "") -> str:
    return (os.environ.get(name) or default).strip()


def _api_key() -> str:
    """Ключ OpenCode Go: env → $HERMES_HOME/.env → /opt/data/.env (як у jev.py)."""
    k = os.environ.get("OPENCODE_API_KEY")
    if k:
        return k.strip()
    home = os.environ.get("HERMES_HOME") or "/opt/data"
    for path in (os.path.join(home, ".env"), "/opt/data/.env"):
        try:
            with open(path, encoding="utf-8", errors="replace") as f:
                for line in f:
                    if line.startswith("OPENCODE_API_KEY="):
                        return line.split("=", 1)[1].strip().strip('"').strip("'")
        except OSError:
            continue
    return ""


def _log(rec: dict, log_path: str | None = None) -> None:
    """Один рядок JSONL на виклик; збій журналу мовчки не ламає відповідь."""
    path = log_path or _env("SENIOR_LOG") or os.path.join(
        os.environ.get("HERMES_HOME") or "/opt/data", "logs", "senior.jsonl")
    try:
        rec["ts"] = time.strftime("%Y-%m-%dT%H:%M:%S%z")
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    except Exception:  # noqa: BLE001
        pass


def _post_json(url: str, payload: dict, key: str, timeout: float, ua: str = UA) -> dict:
    body = json.dumps(payload).encode()
    req = urllib.request.Request(url, data=body, headers={
        "Authorization": "Bearer " + key,
        "Content-Type": "application/json",
        "Accept": "application/json",
        "User-Agent": ua,
        # той самий бакет Go, що й у основного агента (x-opencode-session у config.yaml)
        "x-opencode-session": "hermes-agent-senior",
    })
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode())


def _cost(usage: dict) -> float | None:
    """list_cost з Go-блоку (usage.cost на флет-плані завжди 0)."""
    if not isinstance(usage, dict):
        return None
    for v in ((usage.get("opencode") or {}).get("list_cost"), usage.get("cost")):
        if isinstance(v, (int, float)) and v:
            return round(float(v), 6)
    return None


def _billing(usage: dict) -> str:
    if not isinstance(usage, dict):
        return ""
    return str((usage.get("opencode") or {}).get("billing_source")
               or usage.get("billing_source") or "")


def jev_gate(brief: str, question: str, key: str, threshold: float) -> tuple[float | None, str]:
    """Дешевий гейт: (score, error). Помилка — не блокує (fail-open)."""
    url = _env("JEV_URL") or DEFAULT_JEV_URL
    model = _env("JEV_MODEL") or DEFAULT_JEV_MODEL
    state = brief if not question else (question + "\n\n" + brief)
    try:
        out = _post_json(url, {
            "model": model,
            "state": state[:8000],
            "questions": {"q": {"type": "noul", "instructions": GATE_QUESTION}},
        }, key=key, timeout=30, ua="hermes-agent-senior/1.0 (pragmatrans)")
        score = float(out["answers"]["q"]["noul"])
        return score, ""
    except Exception as exc:  # noqa: BLE001 -- гейт падає відкрито
        return None, f"{type(exc).__name__}: {exc}"[:200]


def senior_chat(brief: str, model: str, base: str, key: str) -> dict:
    """Один tool-free chat completion до сильної моделі; повертає сирі поля відповіді."""
    url = (base or DEFAULT_BASE).rstrip("/") + "/chat/completions"
    out = _post_json(url, {
        "model": model,
        "messages": [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": brief},
        ],
        "max_tokens": 1200,
        "stream": False,
    }, key=key, timeout=150)
    choice = (out.get("choices") or [{}])[0]
    msg = choice.get("message") or {}
    answer = (msg.get("content") or "").strip()
    if not answer:  # деякі reasoning-моделі кладуть текст у reasoning_content
        answer = (msg.get("reasoning_content") or "").strip()
    return {
        "answer": answer,
        "model": out.get("model") or model,
        "usage": out.get("usage") or {},
        "billing_source": out.get("billing_source") or (out.get("usage") or {}).get("billing_source"),
        "raw_keys": sorted(out.keys()),
    }


def ask_senior(question: str, facts: str = "", *, model: str | None = None,
               threshold: float | None = None, base: str | None = None,
               key: str | None = None, gate=None, chat=None,
               log_path: str | None = None) -> dict:
    """Ядро тула. gate/chat — ін'єкції для канарки (без мережі)."""
    question = (question or "").strip()
    facts = (facts or "").strip()
    if not question:
        return {"success": False, "error": "question is required"}
    brief = question + ("\n\nFACTS:\n" + facts if facts else "")
    if len(brief) > MAX_BRIEF_CHARS:
        brief = brief[:MAX_BRIEF_CHARS] + "\n[truncated]"
    model = (model or _env("SENIOR_MODEL") or DEFAULT_MODEL).strip()
    base = base or _env("SENIOR_BASE") or DEFAULT_BASE
    th = threshold if threshold is not None else float(_env("SENIOR_GATE") or DEFAULT_THRESHOLD)
    key = key if key is not None else _api_key()

    t0 = time.time()
    if gate is None:
        if not key:
            return {"success": False, "error": "OPENCODE_API_KEY is not configured"}
        score, gate_err = jev_gate(brief, question, key, th)
    else:
        score, gate_err = gate(question, facts)
    if score is not None and score < th:
        _log({"kind": "ask_senior", "gate": score, "threshold": th, "called": False,
              "model": model, "q_len": len(question), "facts_len": len(facts)}, log_path)
        return {
            "success": True, "called": False, "gate": score, "threshold": th,
            "hint": ("Jev says this is not worth a senior call (score below threshold) — "
                     "answer it yourself; raise effort/model only if it still fails."),
        }

    if chat is None:
        if not key:
            return {"success": False, "error": "OPENCODE_API_KEY is not configured"}
        try:
            res = senior_chat(brief, model, base, key)
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode(errors="replace")[:300]
            err = f"HTTP {exc.code}: {detail}"
            _log({"kind": "ask_senior", "gate": score, "called": True, "model": model, "ok": False,
                  "error": err, "q_len": len(question), "facts_len": len(facts)}, log_path)
            return {"success": False, "error": err, "gate": score}
        except Exception as exc:  # noqa: BLE001
            err = f"{type(exc).__name__}: {exc}"
            _log({"kind": "ask_senior", "gate": score, "called": True, "model": model, "ok": False,
                  "error": err[:200], "q_len": len(question), "facts_len": len(facts)}, log_path)
            return {"success": False, "error": err, "gate": score}
    else:
        res = chat(brief)

    answer = (res.get("answer") or "").strip()
    if not answer:
        _log({"kind": "ask_senior", "gate": score, "called": True, "model": model, "ok": False,
              "error": "empty answer", "q_len": len(question), "facts_len": len(facts)}, log_path)
        return {"success": False, "error": "senior model returned an empty answer",
                "model": res.get("model"), "gate": score}
    usage = res.get("usage") or {}
    cost = _cost(usage) if isinstance(usage, dict) else None
    _log({"kind": "ask_senior", "gate": score, "threshold": th, "called": True, "model": model,
          "ok": True, "q_len": len(question), "facts_len": len(facts), "tok": usage,
          "cost": cost, "billing": res.get("billing_source") or _billing(usage),
          "ms": int((time.time() - t0) * 1000)}, log_path)
    bill = res.get("billing_source") or _billing(usage)
    out = {"success": True, "called": True, "answer": answer, "model": res.get("model") or model,
           "gate": score, "usage": usage, "cost": cost}
    if bill:
        out["billing_source"] = bill
    if gate_err:
        out["gate_error"] = gate_err
    return out


def handle_ask_senior(args: dict, **_: object) -> str:
    try:
        out = ask_senior(str(args.get("question", "")), str(args.get("facts", "")))
        return json.dumps(out, ensure_ascii=False)
    except Exception as exc:  # noqa: BLE001 -- межа тула: не валимо тур
        return json.dumps({"success": False, "error": f"{type(exc).__name__}: {exc}"},
                          ensure_ascii=False)


def register(ctx) -> None:
    ctx.register_tool(name="ask_senior", toolset="senior_advisor",
                      schema=ASK_SENIOR, handler=handle_ask_senior,
                      description="Ask a stronger model (clean context) for advice",
                      emoji="🎓")


__all__ = ["register", "handle_ask_senior", "ask_senior", "ASK_SENIOR"]
