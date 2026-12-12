#!/bin/sh
# post-deploy-check.sh — один рядок «OK» або список того, що не так, після пересидки.
#
# Навіщо: чек-лист tools13 казав «мусить бути 22 джоби», а в нас виявилось 20 — і ніхто не
# помітив, бо звіряли з памʼяттю. LocalUI у чек-листі не було взагалі, і саме він ліг.
# Тепер звіряємо зі станом, а не з памʼяттю: еталон джоб лежить у /opt/data/.deploy-expected.json
# ({"jobs": 22}), і його оновлюють СВІДОМО, коли додають/прибирають джобу.
set -u
T=/etc/hermes-tools.txt
BAD=""

tag=$(sed -n 's/^# build tag: *//p' "$T" 2>/dev/null | head -1)
ver=$(/opt/hermes/bin/hermes --version 2>/dev/null | head -1)

# 1) версія hermes відповідає тегу образу (тег містить версію на початку: v1.0.2-tools14)
case "$tag" in
  v*)
    want=${tag#v}; want=${want%%-*}
    case "$ver" in
      *"$want"*) : ;;
      *) BAD="$BAD
  • версія '$ver' не збігається з тегом образу '$tag'" ;;
    esac ;;
  *) BAD="$BAD
  • у /etc/hermes-tools.txt немає '# build tag:'" ;;
esac

# 2) кількість джоб проти еталону (лише якщо еталон є)
EXP=/opt/data/.deploy-expected.json
if [ -f "$EXP" ] && [ -f /opt/data/cron/jobs.json ]; then
  n=$(python3 -c "import json;d=json.load(open('/opt/data/cron/jobs.json'));print(len(d if isinstance(d,list) else d.get('jobs',[])))" 2>/dev/null || echo -1)
  want_n=$(python3 -c "import json;print(json.load(open('$EXP')).get('jobs',-1))" 2>/dev/null || echo -1)
  [ "$n" = "$want_n" ] || BAD="$BAD
  • джоб $n, а еталон каже $want_n — якщо це навмисно, онови $EXP"
fi

# 3) порти, які мусять слухати (перевіряємо реальним конектом, не «процес є»)
for p in 8787 9120; do
  timeout 3 bash -c "exec 3<>/dev/tcp/127.0.0.1/$p" 2>/dev/null \
    || BAD="$BAD
  • :$p не відповідає"
done
# camofox живе окремим контейнером/тунелем — попередження, не провал
timeout 3 bash -c "exec 3<>/dev/tcp/127.0.0.1/9377" 2>/dev/null \
  || BAD="$BAD
  • :9377 (camofox) не відповідає — браузерних тулів немає"

# 4) хаб пошти (лише якщо є токен)
HUB=https://hub.hermes-vps.pp.ua/health
if [ -f /opt/data/.secrets/hub-tokens.json ]; then
  code=$(curl -s -o /dev/null -m 8 -w '%{http_code}' "$HUB" 2>/dev/null || echo 000)
  [ "$code" = "200" ] || BAD="$BAD
  • hub /health → $code"
fi

if [ -z "$BAD" ]; then
  echo "OK  $tag · $ver"
else
  echo "НЕ ОК:"
  printf '%s\n' "$BAD"
  exit 1
fi
