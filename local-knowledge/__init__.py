"""local-knowledge: one thin tool facade over notes_index.py.

Design rule (hermes-agent references/context-engine-plugins.md): one index module,
thin facades. This plugin adds the agent-facing facade only; the CLI, cron tick and
tests stay in /opt/data/scripts/notes_index*.py.
"""
from __future__ import annotations

import importlib.util
import json
import os
import sqlite3
from pathlib import Path
from typing import Any

# Which notes_index.py to load, in order: env override (tests) -> the volume copy
# (lets a host hot-fix without rebuilding the image) -> the bundled copy beside
# this plugin (the image layer, so the tool travels with the image).
INDEX_SCRIPT = Path("/opt/data/scripts/notes_index.py")
BUNDLED_INDEX = Path(__file__).resolve().with_name("notes_index.py")
ROOTS = {
    "notes": "/opt/data/notes",
    "skills": "/opt/data/skills",
    "projects": "/opt/data/projects",
}

NOTES_SEARCH = {
    "name": "notes_search",
    "description": (
        "Search the local markdown knowledge base (notes, skills, projects docs) with SQLite "
        "FTS5/BM25 and returns path + heading path + snippet. Use when the topic is likely in "
        "local markdown but search_files gave zero, or when the wording is a paraphrase or "
        "mixed-language. For exact identifiers use search_files; for past conversations use "
        "session_search; for archived tool outputs use saved_output_search."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "query": {
                "type": "string",
                "description": "Natural-language query, 1-12 tokens work best.",
            },
            "limit": {
                "type": "integer",
                "minimum": 1,
                "maximum": 20,
                "default": 8,
                "description": "Maximum files to return.",
            },
            "scope": {
                "type": "string",
                "enum": ["all", "notes", "skills", "projects"],
                "default": "all",
                "description": "Restrict the search to one indexed root.",
            },
        },
        "required": ["query"],
    },
}


def _index_script() -> Path:
    env = os.environ.get("LOCAL_KNOWLEDGE_INDEX", "").strip()
    if env:
        return Path(env)
    return INDEX_SCRIPT if INDEX_SCRIPT.is_file() else BUNDLED_INDEX


def _load_index() -> Any:
    path = _index_script()
    spec = importlib.util.spec_from_file_location("local_knowledge_notes_index", path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"cannot load {path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def handle_notes_search(args: dict, **_: Any) -> str:
    try:
        ni = _load_index()
        query = str(args.get("query", "")).strip()
        if not query:
            return json.dumps({"success": False, "error": "query is required"},
                              ensure_ascii=False)
        try:
            limit = int(args.get("limit", 8))
        except (TypeError, ValueError):
            limit = 8
        limit = max(1, min(limit, 20))
        scope = str(args.get("scope", "all"))
        roots = None if scope == "all" else [ROOTS[scope]]
        conn, _ = ni.prepare(roots=ni.ROOTS if roots is None else roots)
        try:
            rows = ni.search(conn, query, limit=limit, roots=roots)
        except sqlite3.DatabaseError:
            conn.close()
            ni.rebuild(ni.DB_PATH, ni.ROOTS)
            conn = ni.connect()
            rows = ni.search(conn, query, limit=limit, roots=roots)
        finally:
            conn.close()
        return json.dumps({"success": True, "results": rows}, ensure_ascii=False)
    except Exception as exc:  # noqa: BLE001 -- tool boundary: report, do not crash the turn
        return json.dumps({"success": False, "error": f"{type(exc).__name__}: {exc}"},
                          ensure_ascii=False)


def register(ctx) -> None:
    ctx.register_tool(name="notes_search", toolset="local_knowledge",
                      schema=NOTES_SEARCH, handler=handle_notes_search, emoji="🔎")


__all__ = ["register", "handle_notes_search"]
