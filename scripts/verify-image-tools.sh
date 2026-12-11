#!/bin/sh
# Пари «пакет → бінарник» + регресійні проби на самі проби.
#
# Навіщо: 29.11 дві проби дали хибний FAIL — `strings` друкує лише рядки ≥4 символів,
# а `diff` повертає 1, коли є різниця (ланцюжок `&&` обривався). Хибно-червоний тест
# гірший за відсутній: він або ховає справжню поломку, або змушує вірити «воно зламалось».
set -u
fail=0

pairs='
poppler-utils:pdftotext
zbar-tools:zbarimg
qrencode:qrencode
sqlite3:sqlite3
vim-common:xxd
tcpdump:tcpdump
git-lfs:git-lfs
unzip:unzip
7zip:7z
netcat-openbsd:nc
rsync:rsync
file:file
patch:patch
strace:strace
iproute2:ip
bind9-dnsutils:dig
lsof:lsof
socat:socat
zstd:zstd
xz-utils:xz
binutils:nm
aria2:aria2c
wget:wget
'

for pair in $pairs; do
  pkg=${pair%%:*}; bin=${pair##*:}
  if ! dpkg -s "$pkg" >/dev/null 2>&1; then
    echo "✖ пакет $pkg не стоїть (очікували заради $bin)"; fail=1; continue
  fi
  command -v "$bin" >/dev/null 2>&1 || { echo "✖ $pkg стоїть, але $bin не в PATH"; fail=1; }
done

# --- регресійні проби: фіксують саме ті випадки, де тест брехав ---
# strings: рядки коротші за 4 символи не друкуються
out=$(printf 'abc\nabcdefgh\n' | strings)
case "$out" in
  *abcdefgh*) : ;;
  *) echo "✖ strings не надрукував довгий рядок"; fail=1 ;;
esac
case "$out" in
  *abc*) echo "✖ strings надрукував рядок коротший за 4 символи"; fail=1 ;;
esac

# diff: rc=1 = «є різниця», і це УСПІХ проби, а не збій
a=$(mktemp) || a=/tmp/.vit-a; b=$(mktemp) || b=/tmp/.vit-b
printf 'one\n' >"$a"; printf 'two\n' >"$b"
diff "$a" "$b" >/dev/null 2>&1; rc=$?
[ "$rc" = 1 ] || { echo "✖ diff: на різницю очікували rc=1, отримали $rc"; fail=1; }
rm -f "$a" "$b"

# sqlite3: --version мовчить про ABI-mismatch, тому справжній запит
[ "$(sqlite3 :memory: 'select 42')" = "42" ] || { echo "✖ sqlite3 не виконує запит"; fail=1; }

# jq/gh/yq/py-spy — версії без мережі
for bin in jq gh yq py-spy; do
  command -v "$bin" >/dev/null 2>&1 || { echo "✖ немає $bin"; fail=1; }
done

[ "$fail" = 0 ] && echo "verify-image-tools: ок"
exit "$fail"
