#!/bin/sh
# localui-boot: підняти LocalUI (:8787) на старті контейнера, не чекаючи 2-хвилинного крона.
#
# Код LocalUI живе на ТОМІ (/opt/data), а не в образі. Найперший етап s6 може відпрацювати
# раніше, ніж том стане видимим — і тоді наївна перевірка `-x` мовчки виходить. Саме це
# замаскувало проблему 12.12: хук «працював», а :8787 піднімав крон через 2 хв.
# Тому: (1) чекаємо теку з ретраями, (2) ЗАВЖДИ пишемо рядок у лог — щоб наступного разу
# було видно, що саме сталося, а не «тихо вийшов».
LOG=/opt/data/logs/localui-boot.log
W=/opt/data/projects/hermes-localui/scripts/watchdog.sh

i=0
while [ "$i" -lt 30 ]; do
  [ -x "$W" ] && break
  sleep 2
  i=$((i + 2))
done

if [ -d /opt/data/logs ]; then
  if [ -x "$W" ]; then
    echo "$(date -u +%Y-%m-%dT%H:%M:%SZ) boot: том зʼявився за ${i}с, запускаю сторож" >>"$LOG"
    # setsid --fork: сторож не має висіти в дереві s6 і не має затримувати bring-up
    setsid --fork sh -c "bash '$W' >>'$LOG' 2>&1" </dev/null
  else
    echo "$(date -u +%Y-%m-%dT%H:%M:%SZ) boot: коду LocalUI на томі нема (чекав ${i}с) — нічого не роблю" >>"$LOG"
  fi
else
  # тому немає взагалі — писати нема куди; у stdio s6 це побачать у docker logs
  echo "localui-boot: /opt/data/logs недоступний після ${i}с очікування"
fi
exit 0
