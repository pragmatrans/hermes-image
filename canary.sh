#!/usr/bin/env bash
# canary.sh — перевіряє, що тулзи в образі не просто існують, а ПРАЦЮЮТЬ.
# Запускати в фінальному образі від того ж uid, що й агент (10000), без caps:
#   docker run --rm --user 10000 ghcr.io/pragmatrans/hermes-image:<tag> /usr/local/bin/canary.sh
# Кожен тест — мінімальна реальна дія (кругова поїздка), не `--version`.
# Вивід: PASS/FAIL по тулу; код виходу 1, якщо є хоч один FAIL.
set -u
TMP="$(mktemp -d)"; trap 'rm -rf "$TMP"' EXIT
FAILS=0
pass() { printf 'PASS  %-10s %s\n' "$1" "$2"; }
fail() { printf 'FAIL  %-10s %s\n' "$1" "$2"; FAILS=$((FAILS+1)); }

# t <назва> <очікуваний підрядок> <команда...>
tr_() {  # те саме, але want = regex
  local name="$1" want="$2"; shift 2
  local out rc
  out="$(timeout 30 "$@" 2>&1)"; rc=$?
  if [ $rc -eq 0 ] && printf '%s' "$out" | grep -qE -- "$want"; then
    pass "$name" "ok"
  else
    fail "$name" "rc=$rc want~'$want' got='$(printf '%s' "$out" | head -2 | tr '\n' ' ' | cut -c1-90)'"
  fi
}

t() {
  local name="$1" want="$2"; shift 2
  local out rc
  out="$(timeout 30 "$@" 2>&1)"; rc=$?
  if [ $rc -eq 0 ] && printf '%s' "$out" | grep -qF -- "$want"; then
    pass "$name" "ok"
  else
    fail "$name" "rc=$rc want='$want' got='$(printf '%s' "$out" | head -2 | tr '\n' ' ' | cut -c1-90)'"
  fi
}

# --- медіа: справжній енкод + проба метаданих ------------------------------
timeout 40 ffmpeg -nostdin -y -f lavfi -i color=c=red:s=64x64:d=1 -c:v libx264 -pix_fmt yuv420p "$TMP/c.mp4" >/dev/null 2>&1 \
  && t ffprobe "h264" ffprobe -v error -show_entries stream=codec_name -of csv=p=0 "$TMP/c.mp4" \
  || fail ffmpeg "не закодував 1 с відео"

# --- node / npm -----------------------------------------------------------
t node "2" node -e "console.log(1+1)"
tr_ npm "^[0-9]+\.[0-9]+" npm --version

# --- git-екосистема -------------------------------------------------------
t gh "gh version" gh --version
t rg "b" rg -o b <<<"abc"
t jq "1" jq -r .a <<< '{"a":1}'
t uv "uv " uv --version

# --- sqlite ---------------------------------------------------------------
t sqlite3 "42" sqlite3 :memory: "select 40+2"

# --- архіви: повний обіг --------------------------------------------------
echo canary >"$TMP/f.txt"
( cd "$TMP" && 7z a -bd a.7z f.txt >/dev/null 2>&1 && 7z x -y -bd -o"$TMP/x" a.7z >/dev/null 2>&1 )
t 7z "canary" cat "$TMP/x/f.txt"
( cd "$TMP" && zip -q z.zip f.txt && unzip -qo z.zip -d zz )
t zip "canary" cat "$TMP/zz/f.txt"
t unzip "canary" cat "$TMP/zz/f.txt"
printf 'canary' | zstd -q -c >"$TMP/f.zst" 2>/dev/null; t zstd "canary" zstd -q -dc "$TMP/f.zst"
printf 'canary' | xz -c >"$TMP/f.xz" 2>/dev/null;  t xz   "canary" xz -dc "$TMP/f.xz"

# --- QR: енкод + декод (zbar) --------------------------------------------
qrencode -o "$TMP/q.png" "canary" 2>/dev/null && t zbarimg "canary" zbarimg -q --raw "$TMP/q.png" \
  || fail qrencode "не згенерував QR"

# --- pdf / текст ----------------------------------------------------------
out="$(pdftotext -v 2>&1)"; printf '%s' "$out" | grep -qi "version" && pass pdftotext "ok" || fail pdftotext "немає -v"

# --- мережа (без виходу в інтернет) --------------------------------------
t dig "DiG" dig -v
t mtr "mtr" mtr --version
t whois "ersion" whois --version
t nc "" nc -h
t lsof "COMMAND" lsof -p $$
t ip "lo" ip -o link show lo
t wget "GNU Wget" wget --version
t socat "socat" socat -V
t aria2c "aria2" aria2c --version
t rsync "rsync" rsync --version
cp "$TMP/f.txt" "$TMP/g.txt" && rsync -q "$TMP/g.txt" "$TMP/h.txt" && t rsync-rt "canary" cat "$TMP/h.txt"

# --- tools13 --------------------------------------------------------------
t xxd "68656c6c6f" bash -c 'printf hello | xxd -p'
t yq "1" yq -r .a <<< '{"a":1}'
t py-spy "py-spy" py-spy --version
# tcpdump: перевіряємо, що капа NET_RAW легітимно стоїть на бінарнику (у bounding set вона є,
# cap_add не потрібен). Реальний capture залежить від трафіку — тому тут саме капа.
# tools20: на NAS (старий Docker 1.11/DSM 6) файлові capabilities не тримаються взагалі
# (docker load втрачає xattr, setcap → Operation not supported). Це властивість хоста, не
# регресія тега — такий хост пропускаємо з INFO, а на звичайному хосту (Mac/VPS/CI) — cap.
if getcap /usr/bin/tcpdump 2>/dev/null | grep -q cap_net_raw; then
  pass tcpdump-cap "ok"
else
  cp /bin/true "$TMP/caprobe" 2>/dev/null && chmod 755 "$TMP/caprobe" 2>/dev/null
  se_out="$(setcap cap_net_raw=ep "$TMP/caprobe" 2>&1)"; se_rc=$?
  if [ $se_rc -ne 0 ] && printf '%s' "$se_out" | grep -qi 'not supported'; then
    printf 'INFO  %-10s хост не тримає file capabilities — пропуск (%s)\n' "tcpdump-cap" "$(printf '%s' "$se_out" | head -1)"
  else
    fail tcpdump-cap "немає cap_net_raw на /usr/bin/tcpdump (setcap rc=$se_rc: $(printf '%s' "$se_out" | head -1))"
  fi
fi

# --- системні -------------------------------------------------------------
t file "text" file -b "$TMP/f.txt"
t ar "GNU ar" ar --version
t ld "GNU ld" ld --version
t strace "strace" strace -V
t patch "patch" patch --version
t less "less" less --version
t adb "Android Debug Bridge" adb version
t hermes "Hermes Agent" /opt/hermes/bin/hermes --version

# --- python: те, що обіцяє образ -----------------------------------------
# Явний venv-python, а не `python3` з PATH: у шелі контейнера PATH може поставити системний
# інтерпретатор попереду (був хибний FAIL на ruamel). Тут перевіряємо саме венв образу.
/opt/hermes/.venv/bin/python - <<'PY' || FAILS=$((FAILS+1))
import importlib.util, sys
need = ["ruamel.yaml", "jinja2", "jwt", "nacl", "PIL", "requests", "httpx", "discord", "lxml"]
miss = [m for m in need if not importlib.util.find_spec(m)]
print(("PASS  python     " + str(len(need) - len(miss)) + "/" + str(len(need))) if not miss
      else "FAIL  python     відсутні: " + ", ".join(miss))
sys.exit(1 if miss else 0)
PY

# --- local-knowledge: bundled notes_search + FTS пошук дією -----------------
python3 - <<'PY' || FAILS=$((FAILS+1))
import importlib.util, json, os, sys, tempfile
from pathlib import Path
tmp = Path(tempfile.mkdtemp(prefix="lk-"))
notes = tmp / "notes"; notes.mkdir()
(notes / "sample.md").write_text("# Canary\n\nThe needlefish swims in the canary pond.\n", encoding="utf-8")
os.environ["NOTES_INDEX_DB"] = str(tmp / "index.db")
os.environ["NOTES_INDEX_ROOTS"] = str(notes)
pdir = Path("/opt/hermes/plugins/local-knowledge")
os.environ["LOCAL_KNOWLEDGE_INDEX"] = str(pdir / "notes_index.py")
spec = importlib.util.spec_from_file_location("lk_plugin", pdir / "__init__.py")
pl = importlib.util.module_from_spec(spec); spec.loader.exec_module(pl)
out = json.loads(pl.handle_notes_search({"query": "needlefish"}))
ok = (pl._index_script() == pdir / "notes_index.py") and bool(out.get("success")) \
     and any("needlefish" in (r.get("snippet") or "") for r in out.get("results", []))
print("PASS  local-kn   notes_search + FTS ok" if ok else "FAIL  local-kn   " + json.dumps(out)[:200])
sys.exit(0 if ok else 1)
PY

# --- senior-advisor: bundled ask_senior, офлайн-шляхи (реєстрація, гейт, лог) -----------
python3 - <<'PY' || FAILS=$((FAILS+1))
import importlib.util, json, sys, tempfile
from pathlib import Path
p = Path("/opt/hermes/plugins/senior-advisor/__init__.py")
spec = importlib.util.spec_from_file_location("sa_plugin", p)
pl = importlib.util.module_from_spec(spec); spec.loader.exec_module(pl)
log = tempfile.mktemp(prefix="senior-", suffix=".jsonl")

class Ctx:
    def __init__(self): self.tools = []
    def register_tool(self, **kw): self.tools.append(kw)

ctx = Ctx(); pl.register(ctx)
t = ctx.tools[0] if ctx.tools else {}
skip = pl.ask_senior("q", "f", key="k", gate=lambda q, f: (0.1, ""),
                     chat=lambda b: (_ for _ in ()).throw(AssertionError("chat called")), log_path=log)
ans = pl.ask_senior("q", "f", key="k", gate=lambda q, f: (0.9, ""),
                    chat=lambda b: {"answer": "ok", "usage": {"opencode": {"list_cost": 0.001, "billing_source": "go"}}},
                    log_path=log)
ok = (t.get("name") == "ask_senior" and t.get("toolset") == "senior_advisor"
      and skip.get("success") is True and skip.get("called") is False
      and ans.get("success") is True and ans.get("answer") == "ok"
      and ans.get("cost") == 0.001 and ans.get("billing_source") == "go"
      and len(open(log).read().splitlines()) == 2)
print("PASS  senior     ask_senior гейт/лог ok" if ok else "FAIL  senior     " + json.dumps([t, skip, ans])[:200])
sys.exit(0 if ok else 1)
PY

# Пари «пакет → бінарник» + проби на проби (окремий скрипт, щоб не тримати дві копії логіки)
if /usr/local/bin/verify-image-tools.sh >/dev/null 2>&1; then
  echo "PASS  tools      пара/проби ok"
else
  echo "FAIL  tools      verify-image-tools.sh"; FAILS=$((FAILS+1))
fi

echo
echo "FAIL усього: $FAILS"
[ "$FAILS" -eq 0 ]
