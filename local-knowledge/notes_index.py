#!/usr/bin/env python3
"""Похідний пошуковий індекс для markdown-нотаток і скілів.

Джерело правди — файли на диску. Індекс завжди можна перебудувати: 368 файлів
індексуються за ~0.6 с (FTS5, stdlib sqlite3, жодних залежностей).

    notes_index.py build [--quiet] [--rebuild]
    notes_index.py search "запит" [--limit 8]
    notes_index.py status

Змінні середовища (для тестів і cron):
    NOTES_INDEX_ROOTS  — каталоги через ':'  (типово /opt/data/notes:/opt/data/skills:/opt/data/projects)
    NOTES_INDEX_DB     — шлях до бази (типово /opt/data/cache/index/notes.db)
    NOTES_INDEX_NOGIT  — 1 = не використовувати git-щабель

Дві гарантії, на яких усе тримається:
  1. Повна перебудова збирається в <db>.new і підміняється через os.replace —
     журнал SQLite тут не потрібен взагалі, тому падіння посеред роботи лишає
     старий індекс цілим.
  2. Після відкриття перевіряються інваріанти (dirty_build, CHUNKER_VERSION,
     кількість chunks == chunks_fts, відсутність осиротілих чанків). Будь-яке
     порушення → перебудова. Тихої поломки бути не може.
"""
import argparse
import hashlib
import json
import os
import re
import sqlite3
import subprocess
import sys
import time
import unicodedata

DB_PATH = os.environ.get("NOTES_INDEX_DB", "/opt/data/cache/index/notes.db")
ROOTS = [p for p in os.environ.get("NOTES_INDEX_ROOTS", "/opt/data/notes:/opt/data/skills:/opt/data/projects").split(":") if p]
CHUNKER_VERSION = 1
MODEL_ID = "fts-only"          # зміниться, коли з'являться ембедінги
MAX_CHUNK = 1200               # символів у чанку
OVERLAP_LINES = 2              # перекриття при розрізанні довгої секції
SCAN_TTL = 30                  # секунд: як часто перевіряти зміни перед пошуком
GIT_TIMEOUT = 5
# SQLite на virtiofs: DELETE/TRUNCATE/PERSIST падають на нових файлах,
# MEMORY/OFF/WAL працюють. Для похідного індексу журнал у RAM — прийнятно,
# а повна перебудова взагалі йде через temp-файл.
JOURNAL_LADDER = ("MEMORY", "OFF", "WAL")
LOG_MAX = 500
_LOG_DIR = os.path.dirname(DB_PATH) or "."


def log(msg):
    """Діагностика йде у файл, не в stdout: у cron будь-який stdout = повідомлення в чат."""
    try:
        path = os.path.join(_LOG_DIR, "notes_index.log")
        os.makedirs(_LOG_DIR, exist_ok=True)
        with open(path, "a", encoding="utf-8") as fh:
            fh.write("[%s] %s\n" % (time.strftime("%Y-%m-%d %H:%M:%S"), msg))
        if os.path.getsize(path) > LOG_MAX * 1024:
            os.replace(path, path + ".1")
    except Exception:
        pass


# ---------------------------------------------------------------- схема / база

SCHEMA = """
CREATE TABLE IF NOT EXISTS files (
    path TEXT PRIMARY KEY,
    root TEXT NOT NULL,
    content_key TEXT NOT NULL,
    mtime REAL, size INTEGER,
    indexed_at TEXT
);
CREATE TABLE IF NOT EXISTS chunks (
    id INTEGER PRIMARY KEY,
    path TEXT NOT NULL,
    ord INTEGER NOT NULL,
    heading_path TEXT NOT NULL,
    text TEXT NOT NULL,
    chunk_key TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS chunks_path ON chunks(path);
CREATE VIRTUAL TABLE IF NOT EXISTS chunks_fts USING fts5(
    text, heading_path, path UNINDEXED, tokenize='unicode61'
);
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);
"""


def connect(path=None):
    path = path or DB_PATH
    global _LOG_DIR
    _LOG_DIR = os.path.dirname(path) or "."
    os.makedirs(_LOG_DIR, exist_ok=True)
    conn, used = None, None
    for mode in JOURNAL_LADDER:
        try:
            conn = sqlite3.connect(path, timeout=10)
            conn.execute("PRAGMA journal_mode=%s" % mode)
            conn.execute("PRAGMA synchronous=OFF")
            conn.executescript(SCHEMA)
            used = mode
            break
        except sqlite3.DatabaseError as exc:
            log("journal_mode=%s не підійшов: %s" % (mode, exc))
            try:
                conn.close()
            except Exception:
                pass
            conn = None
    if conn is None:
        # база нелікувальна — індекс похідний, тому просто перестворюємо
        for suffix in ("", "-journal", "-wal", "-shm"):
            try:
                os.remove(path + suffix)
            except OSError:
                pass
        conn = sqlite3.connect(path, timeout=10)
        conn.execute("PRAGMA journal_mode=MEMORY")
        conn.execute("PRAGMA synchronous=OFF")
        conn.executescript(SCHEMA)
        used = "MEMORY(recreated)"
    conn.row_factory = sqlite3.Row
    log("db=%s journal=%s" % (path, used))
    return conn


def meta_get(conn, key, default=None):
    try:
        row = conn.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
    except sqlite3.DatabaseError:
        return default
    return row["value"] if row else default


def meta_set(conn, key, value):
    conn.execute("INSERT INTO meta(key, value) VALUES (?,?) "
                 "ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, str(value)))


def invariants_ok(conn):
    """Дешева перевірка цілісності: mirror-таблиця FTS, відсутність сиріт, лічильник чанків."""
    try:
        chunks = conn.execute("SELECT count(*) FROM chunks").fetchone()[0]
        fts = conn.execute("SELECT count(*) FROM chunks_fts").fetchone()[0]
        orphans = conn.execute(
            "SELECT count(*) FROM chunks c LEFT JOIN files f ON f.path = c.path "
            "WHERE f.path IS NULL").fetchone()[0]
    except sqlite3.DatabaseError as exc:
        log("інваріанти: %s" % exc)
        return False
    expected = meta_get(conn, "chunks_total")
    if chunks != fts or orphans or (expected is not None and str(chunks) != expected):
        log("інваріанти: chunks=%d fts=%d orphans=%d очікували=%s"
            % (chunks, fts, orphans, expected))
        return False
    return True


# ---------------------------------------------------------------- виявлення змін

def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for block in iter(lambda: fh.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def normalize(text):
    """NFC + нормалізація пробілів. Частина ключа чанка — тому зафіксована версією."""
    return re.sub(r"[ \t]+", " ", unicodedata.normalize("NFC", text)).strip()


def walk_markdown(root):
    out = []

    def onerror(exc):
        log("walk не пройшов: %s" % exc)

    for dirpath, dirnames, names in os.walk(root, onerror=onerror):
        dirnames[:] = [d for d in dirnames if not d.startswith(".")]
        for name in names:
            if name.endswith(".md"):
                out.append(os.path.join(dirpath, name))
    return out


def git_env():
    return dict(os.environ, GIT_TERMINAL_PROMPT="0", GIT_ASKPASS="/bin/true")


def git_run(root, args):
    """Будь-яка проблема (немає git, таймаут, не репо, лок) → None, без винятків."""
    try:
        proc = subprocess.run(["git", "-C", root] + args, capture_output=True,
                              timeout=GIT_TIMEOUT, env=git_env(),
                              stdin=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError) as exc:
        log("git %s → %s" % (" ".join(args), exc))
        return None
    if proc.returncode != 0:
        err = proc.stderr.decode("utf-8", "replace")
        if "not a git repository" not in err:       # типовий стан, не привід для шуму
            log("git %s → rc=%d %s" % (" ".join(args), proc.returncode, err[:200]))
        return None
    return proc.stdout


def git_manifest(root):
    """{clean: {abs_path: 'git:<oid>'}, dirty: {...}} або None, якщо git непридатний.

    Чисті файли не читаємо взагалі: git уже їх хешував.
    Працює лише коли root — корінь репозиторію: `ls-files` віддає шляхи відносно cwd,
    а `status --porcelain` — відносно кореня репо, і на підкаталозі вони розходяться.
    """
    if os.environ.get("NOTES_INDEX_NOGIT") == "1":
        return None
    toplevel = git_run(root, ["rev-parse", "--show-toplevel"])
    if toplevel is None:
        return None
    try:
        top = os.path.realpath(toplevel.decode("utf-8", "replace").strip())
    except Exception:
        return None
    if top != os.path.realpath(root):
        log("git: %s не корінь репозиторію (%s) → fs-щабель" % (root, top))
        return None
    listing = git_run(root, ["ls-files", "-s", "-z"])
    if listing is None:
        return None
    clean = {}
    for entry in listing.split(b"\0"):
        if not entry:
            continue
        try:
            info, path = entry.split(b"\t", 1)
            _mode, oid, _stage = info.split()
        except ValueError:
            return None
        clean[os.path.join(root, path.decode("utf-8", "replace"))] = "git:" + oid.decode()
    status = git_run(root, ["--no-optional-locks", "status", "--porcelain", "-z",
                            "--untracked-files=all"])
    if status is None:
        return None
    dirty = set()
    skip_next = False
    for token in [t for t in status.split(b"\0") if t]:
        if skip_next:            # друга частина перейменування
            skip_next = False
            continue
        code, path = token[:2], token[3:] if len(token) > 3 else b""
        if code[:1] in (b"R", b"C"):
            skip_next = True
        dirty.add(os.path.join(root, path.decode("utf-8", "replace")))
    for path in dirty:
        clean.pop(path, None)
    return {"clean": clean, "dirty": dirty}


def collect_changes(conn, root):
    """{path: content_key} — що треба (пере)індексувати; і список зниклих шляхів.

    Присутність файлів беремо з диска (дешевий walk), а ключі — з git, де він їх знає.
    Так файли, які git ігнорує, не випадають з індексу, а видалені tracked-файли
    не лишають зомбі-чанків.
    """
    known = {row["path"]: (row["content_key"], row["mtime"], row["size"])
             for row in conn.execute("SELECT path, content_key, mtime, size FROM files WHERE root=?",
                                     (root,))}
    present = set(walk_markdown(root))
    manifest = git_manifest(root)
    git_keys, dirty = {}, set()
    if manifest:
        for path, key in manifest["clean"].items():
            if path in present:
                git_keys[path] = key
        for path in manifest["dirty"]:
            if path in present:
                dirty.add(path)

    todo = {}
    for path in present:
        cached = known.get(path)
        if path in git_keys:
            if not cached or cached[0] != git_keys[path]:
                todo[path] = git_keys[path]
            continue
        try:
            st = os.stat(path)
        except OSError as exc:
            log("stat не пройшов %s: %s" % (path, exc))
            continue
        if cached and path not in dirty and cached[0].startswith("sha:") \
                and cached[1] == st.st_mtime and cached[2] == st.st_size \
                and os.environ.get("NOTES_INDEX_FORCE_HASH") != "1":
            continue          # mtime+size не змінились — файл не читаємо
        try:
            key = "sha:" + sha256_file(path)
        except OSError as exc:
            log("не читається %s: %s" % (path, exc))
            continue
        if cached and cached[0] == key:
            conn.execute("UPDATE files SET mtime=?, size=? WHERE path=?",
                         (st.st_mtime, st.st_size, path))
            continue
        todo[path] = key

    removed = sorted(p for p in known if p not in present)
    return todo, removed


# ---------------------------------------------------------------- чанкування

HEADING = re.compile(r"^(#{1,6})\s+(.*)$")
FENCE = re.compile(r"^\s*(`{3,}|~{3,})")
FRONTMATTER_KEY = re.compile(r"^[\w.-]+\s*:")


def strip_frontmatter(text):
    """Знімаємо YAML-frontmatter, але не тематичний розділювач `---` у тексті."""
    if not text.startswith("---"):
        return text
    lines = text.splitlines()
    if len(lines) < 3 or lines[0].strip() != "---":
        return text
    for idx in range(1, min(len(lines), 50)):
        if lines[idx].strip() == "---":
            body = lines[1:idx]
            if body and all(FRONTMATTER_KEY.match(l) or not l.strip() for l in body):
                return "\n".join(lines[idx + 1:]).lstrip("\n")
            return text
    return text


def split_long(text, max_len=MAX_CHUNK, overlap=OVERLAP_LINES):
    """Ріжемо довгу секцію по порожніх рядках, тримаючи перекриття в 2 рядки."""
    paragraphs, buf = [], []
    for line in text.splitlines():
        if line.strip() == "":
            if buf:
                paragraphs.append("\n".join(buf))
                buf = []
        else:
            buf.append(line)
    if buf:
        paragraphs.append("\n".join(buf))

    chunks, current = [], []
    for para in paragraphs:
        candidate = "\n\n".join(current + [para])
        if current and len(candidate) > max_len:
            chunks.append("\n\n".join(current))
            tail = current[-1].splitlines()[-overlap:] if overlap else []
            current = tail + [para]
        else:
            current.append(para)
    if current:
        chunks.append("\n\n".join(current))
    # страховка від абзацу, довшого за ліміт: ріжемо навпростець
    out = []
    for chunk in chunks:
        while len(chunk) > max_len * 2:
            out.append(chunk[:max_len])
            chunk = chunk[max_len - max_len // 10:]
        if chunk.strip():
            out.append(chunk)
    return out


def chunk_markdown(text):
    """Секції по заголовках; у кожного чанка — повний шлях заголовків."""
    text = strip_frontmatter(text)
    sections, stack, buf = [], [], []
    fence = None          # маркер відкритого блоку коду

    def flush():
        body = "\n".join(buf).strip()
        if body:
            sections.append((" / ".join(t for _, t in stack), body))
        buf.clear()

    for line in text.splitlines():
        marker = FENCE.match(line)
        if marker:
            token = marker.group(1)
            if fence is None:
                fence = token[0]
            elif token[0] == fence:
                fence = None
            buf.append(line)
            continue
        match = None if fence else HEADING.match(line)
        if match:
            flush()
            level, title = len(match.group(1)), match.group(2).strip()
            while stack and stack[-1][0] >= level:
                stack.pop()
            stack.append((level, title))
            buf.append(title)          # заголовок лишаємо в тексті чанка
            continue
        buf.append(line)
    flush()

    out = []
    for heading_path, body in sections:
        for piece in split_long(body):
            out.append({"heading_path": heading_path, "text": piece})
    return out


def chunk_key(heading_path, text):
    raw = "%s|%s|%s|%s" % (CHUNKER_VERSION, MODEL_ID, heading_path, normalize(text))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


# ---------------------------------------------------------------- запис індексу

def drop_path(conn, path):
    rows = conn.execute("SELECT id FROM chunks WHERE path=?", (path,)).fetchall()
    for row in rows:
        conn.execute("DELETE FROM chunks_fts WHERE rowid=?", (row["id"],))
    conn.execute("DELETE FROM chunks WHERE path=?", (path,))


def index_file(conn, root, path, content_key):
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as fh:
            text = fh.read()
        st = os.stat(path)
    except OSError as exc:
        log("не читається %s: %s" % (path, exc))
        return 0
    drop_path(conn, path)
    count = 0
    for ord_, chunk in enumerate(chunk_markdown(text)):
        cur = conn.execute(
            "INSERT INTO chunks(path, ord, heading_path, text, chunk_key) VALUES (?,?,?,?,?)",
            (path, ord_, chunk["heading_path"], chunk["text"],
             chunk_key(chunk["heading_path"], chunk["text"])))
        conn.execute("INSERT INTO chunks_fts(rowid, text, heading_path, path) VALUES (?,?,?,?)",
                     (cur.lastrowid, chunk["text"], chunk["heading_path"], path))
        count += 1
    conn.execute("INSERT INTO files(path, root, content_key, mtime, size, indexed_at) "
                 "VALUES (?,?,?,?,?,?) ON CONFLICT(path) DO UPDATE SET "
                 "root=excluded.root, content_key=excluded.content_key, mtime=excluded.mtime, "
                 "size=excluded.size, indexed_at=excluded.indexed_at",
                 (path, root, content_key, st.st_mtime, st.st_size,
                  time.strftime("%Y-%m-%dT%H:%M:%S")))
    return count


def sync(conn, roots):
    """Одна транзакція. Прапор dirty_build ставимо ДО запису, знімаємо після коміту."""
    meta_set(conn, "dirty_build", "1")
    conn.commit()
    files = chunks = 0
    removed_total = 0
    for root in roots:
        if not os.path.isdir(root):
            log("немає каталогу %s — рядки не чіпаємо" % root)
            continue
        todo, removed = collect_changes(conn, root)
        for path, key in todo.items():
            chunks += index_file(conn, root, path, key)
            files += 1
        for path in removed:
            drop_path(conn, path)
            conn.execute("DELETE FROM files WHERE path=?", (path,))
            removed_total += 1
    conn.commit()
    meta_set(conn, "dirty_build", "0")
    meta_set(conn, "chunker_version", CHUNKER_VERSION)
    meta_set(conn, "model_id", MODEL_ID)
    meta_set(conn, "chunks_total",
             conn.execute("SELECT count(*) FROM chunks").fetchone()[0])
    meta_set(conn, "last_scan", time.time())
    conn.commit()
    return {"files": files, "chunks": chunks, "removed": removed_total}


def rebuild(path, roots):
    """Повна перебудова через <db>.new + os.replace: старий індекс цілий до останньої миті.

    Якщо якогось кореня зараз немає — не перебудовуємо взагалі, щоб не витерти
    його рядки через тимчасову відсутність каталогу.
    """
    missing = [r for r in roots if not os.path.isdir(r)]
    if missing:
        log("rebuild пропущено, немає каталогу: %s" % ", ".join(missing))
        return {"files": 0, "chunks": 0, "removed": 0, "skipped": True}
    tmp = path + ".new"
    for suffix in ("", "-journal", "-wal", "-shm"):
        try:
            os.remove(tmp + suffix)
        except OSError:
            pass
    conn = connect(tmp)
    try:
        stats = sync(conn, roots)
    finally:
        conn.close()
    os.replace(tmp, path)
    for suffix in ("-journal", "-wal", "-shm"):
        try:
            os.remove(path + suffix)
        except OSError:
            pass
    log("rebuild: files=%d chunks=%d" % (stats["files"], stats["chunks"]))
    return stats


def prepare(path=None, roots=None):
    """Відкрити індекс і вилікувати його, якщо він брудний, битий або застарілий.

    Повертає (conn, stats) — stats не None, якщо робили повну перебудову.
    """
    path = path or DB_PATH
    roots = roots if roots is not None else ROOTS
    conn = connect(path)
    reason = None
    if meta_get(conn, "dirty_build") == "1":
        reason = "незавершений build"
    elif meta_get(conn, "chunker_version") not in (None, str(CHUNKER_VERSION)):
        reason = "змінився CHUNKER_VERSION"
    elif not invariants_ok(conn):
        reason = "розсинхрон chunks/chunks_fts"
    if not reason:
        return conn, None
    log("%s — повна перебудова" % reason)
    conn.close()
    stats = rebuild(path, roots)
    return connect(path), stats


# ---------------------------------------------------------------- запит

def build_query(raw):
    """Токени в лапках через OR; лапки й двокрапки в термінах ламають FTS — прибираємо."""
    tokens = [t for t in re.split(r"\s+", raw.strip()) if t]
    cleaned = []
    for token in tokens[:12]:
        token = re.sub(r'["\'`*()^:]', " ", token).strip()
        if token:
            cleaned.append('"%s"' % token)
    return " OR ".join(cleaned)


def fresh_enough(conn):
    last = meta_get(conn, "last_scan")
    try:
        return last is not None and time.time() - float(last) < SCAN_TTL
    except ValueError:
        return False


def search(conn, raw, limit=8, roots=None):
    """BM25-пошук. Один файл — один рядок (найкращий чанк), без дублів по шляху."""
    if not raw.strip():
        return []
    roots = roots if roots is not None else ROOTS
    if not fresh_enough(conn):
        sync(conn, roots)
    match = build_query(raw)
    if not match:
        return []
    limit = max(1, min(int(limit), 50))
    where = "WHERE chunks_fts MATCH ?"
    params = [match]
    if roots is not None:
        where += " AND fi.root IN (%s)" % ",".join("?" for _ in roots)
        params.extend(roots)
    rows = conn.execute(
        "SELECT f.path, f.heading_path, snippet(chunks_fts, 0, '[', ']', '…', 12) AS snip, "
        "       bm25(chunks_fts) AS score "
        "FROM chunks_fts f "
        "JOIN files fi ON fi.path = f.path "      # антизомбі: чанк без файлу не видаємо
        "JOIN chunks c ON c.id = f.rowid "         # антирозсинхрон: fts без чанка не видаємо
        + where + " ORDER BY score LIMIT ?",
        params + [limit * 4]).fetchall()
    out, seen = [], set()
    for row in rows:
        if row["path"] in seen:
            continue
        seen.add(row["path"])
        out.append({"path": row["path"], "heading": row["heading_path"],
                    "snippet": row["snip"], "score": round(row["score"], 3)})
        if len(out) >= limit:
            break
    return out


# ---------------------------------------------------------------- CLI

def cmd_build(args):
    healed = None
    conn, healed = prepare()
    stats = healed or sync(conn, ROOTS)
    if not args.quiet:
        print("files=%d chunks=%d removed=%d" % (stats["files"], stats["chunks"], stats["removed"]))
    return 0


def cmd_search(args):
    conn, healed = prepare()
    try:
        rows = search(conn, args.query, args.limit)
    except sqlite3.DatabaseError as exc:
        log("пошук упав (%s) — перебудова і повтор" % exc)
        conn.close()
        rebuild(DB_PATH, ROOTS)
        conn = connect()
        rows = search(conn, args.query, args.limit)
    if args.json:
        print(json.dumps(rows, ensure_ascii=False, indent=1))
        return 0
    if not rows:
        print("нічого не знайдено")
        return 0
    for row in rows:
        print("• %s%s" % (row["path"].replace("/opt/data/", ""),
                          ("  [" + row["heading"] + "]") if row["heading"] else ""))
        print("  %s" % re.sub(r"\s+", " ", row["snippet"]))
    return 0


def cmd_status(args):
    conn, _ = prepare()
    files = conn.execute("SELECT count(*) AS n FROM files").fetchone()["n"]
    chunks = conn.execute("SELECT count(*) AS n FROM chunks").fetchone()["n"]
    size = os.path.getsize(DB_PATH) if os.path.exists(DB_PATH) else 0
    print("files=%d chunks=%d db=%.2fMB chunker=%s model=%s ok=%s last_scan=%s"
          % (files, chunks, size / 1e6, meta_get(conn, "chunker_version"),
             meta_get(conn, "model_id"), invariants_ok(conn), meta_get(conn, "last_scan")))
    for root in ROOTS:
        n = conn.execute("SELECT count(*) AS n FROM files WHERE root=?", (root,)).fetchone()["n"]
        print("  %-24s %d" % (root, n))
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(description="Пошуковий індекс нотаток і скілів")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_build = sub.add_parser("build", help="переіндексити змінене")
    p_build.add_argument("--quiet", action="store_true", help="нічого не друкувати (для cron)")
    p_build.add_argument("--rebuild", action="store_true", help="повна перебудова з нуля")
    p_build.set_defaults(func=cmd_build)

    p_search = sub.add_parser("search", help="пошук")
    p_search.add_argument("query")
    p_search.add_argument("--limit", type=int, default=8)
    p_search.add_argument("--json", action="store_true")
    p_search.set_defaults(func=cmd_search)

    p_status = sub.add_parser("status", help="стан індексу")
    p_status.set_defaults(func=cmd_status)

    args = parser.parse_args(argv)
    if getattr(args, "rebuild", False):
        stats = rebuild(DB_PATH, ROOTS)
        if not args.quiet:
            print("files=%d chunks=%d removed=%d" % (stats["files"], stats["chunks"],
                                                     stats["removed"]))
        return 0
    try:
        return args.func(args)
    except BrokenPipeError:                      # вивід у `head`/`less` — не привід для traceback
        return 0
    except sqlite3.DatabaseError as exc:
        log("SQLite збій: %s" % exc)
        stats = rebuild(DB_PATH, ROOTS)
        log("перебудовано після збою: files=%d chunks=%d" % (stats["files"], stats["chunks"]))
        return 0


if __name__ == "__main__":
    sys.exit(main())
