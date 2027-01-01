# Mirror of the Hermes runtime we actually run, plus the tools we kept installing by hand.
#
# Labels + /etc/hermes-tools.txt: щоб «що змінилось між двома тегами» було diff-ом, а не
# археологією. base — пінений дайджест, решта — інвентар, знятий під час збірки.
#
# Why: the base image is pinned by digest, so this is the exact Hermes currently
# deployed. If upstream moves latest and breaks something, we pull our own v0.22.7
# and get back to a working state.
#
# Scope rule: code + tools in layers, state in the volume. Config, skills, plugins,
# cron and sessions live in /opt/data (git-snapshotted, synced between the two
# brothers) and must never be baked here — they change daily, and a layer would
# silently drift from the Mac side. Secrets never go into any layer, not even base64.
#
# ЄДИНІ СВІДОМІ ВИНЯТКИ (рішення власника): bundled-плагіни, щоб тул їхав з образом на будь-який
# інстанс, а не копіювався руками. Це заморожений код, не щоденний стан; том має пріоритет:
#   * local-knowledge (26.12): notes_search + його копія notes_index.py; /opt/data/plugins/local-knowledge
#     (якщо є) перекриває bundled-копію, а /opt/data/scripts/notes_index.py перекриває вбудований індекс.
#   * senior-advisor (26.12): ask_senior — сильна модель на чистий контекст за Jev-гейтом
#     (рішення: hermes-notes decisions/2026-12-26-senior-advisor-in-image.md).
#     /opt/data/plugins/senior-advisor, якщо з'явиться, перекриває bundled-копію.
#
# No config here on purpose: /opt/data is a volume and config lives in git snapshots
# (scripts/zriz.sh), not in image layers.
ARG BASE=nousresearch/hermes-agent:v1.1.2@sha256:9f8dd7b15c93167a77a9fc0b72eca822d1ff35c322f5cdd0381c3bb18ca3d312
FROM ${BASE}

USER root

ARG BASE
ARG GH_VERSION=2.102.0
ARG JQ_VERSION=1.7.1
ARG YQ_VERSION=4.54.3
ARG YQ_SHA_AMD64=129534601871538efe0ba4c5e62a34fb1d5f469bcb975c4fddeb467d82974973
ARG YQ_SHA_ARM64=89f69310b61b68d1245065a1241d1fc843f7a36cd6103ffd77ad987613bd1b67
ARG PYSPY_VERSION=0.4.4
ARG PYSPY_SHA_AMD64=286a9ab113d255ffc10bf7e7fe2ae78c82d0dedb95259888e72935cdbd8f41d2
ARG PYSPY_SHA_ARM64=a91503bfd625a8ebb304f02ebfe34dd8a5e9873043e6e39138d310840cec18cb

# gh + jq: installed by hand after every migration before this image existed.
RUN set -eux; \
    arch="$(dpkg --print-architecture)"; \
    curl -fsSL -o /usr/local/bin/jq \
        "https://github.com/jqlang/jq/releases/download/jq-${JQ_VERSION}/jq-linux-${arch}"; \
    chmod 0755 /usr/local/bin/jq; \
    curl -fsSL "https://github.com/cli/cli/releases/download/v${GH_VERSION}/gh_${GH_VERSION}_linux_${arch}.tar.gz" \
        | tar -xz -C /tmp; \
    install -m 0755 "/tmp/gh_${GH_VERSION}_linux_${arch}/bin/gh" /usr/local/bin/gh; \
    rm -rf "/tmp/gh_${GH_VERSION}_linux_${arch}"; \
    gh --version; jq --version

# Tool layer: each of these was a manual install inside a live container at least once.
#   poppler-utils — pdftotext for reading PDFs without a Python stack
#   zbar-tools    — zbarimg: we verify QR codes we generate (WireGuard profile)
#   qrencode      — generate QR codes (same WireGuard case)
#   git-lfs       — Asuswrt-Merlin trees and vendor blobs use LFS
#   sqlite3       — ad-hoc inspection of state.db without writing a Python one-liner
#   xxd           — магічні байти прошивок/архівів без python3 -c на кожен чох (tools13)
#   tcpdump       — «хто стукає»/«DNS бреше» пакетним доказом (tools13); капа NET_RAW є в
#                   bounding set, тому працює через setcap, без cap_add у compose
# pyyaml БІЛЬШЕ НЕ СТАВИМО: починаючи з 1.0.0 venv «sealed» і pip у ньому немає, а весь наш код
# давно читає YAML через ruamel.yaml (він у 1.0.0 — core-залежність). Перевірено: жоден наш скрипт
# не робить `import yaml`.
RUN set -eux; \
    apt-get -o Acquire::Retries=3 update; \
    apt-get -o Acquire::Retries=3 install -y --no-install-recommends \
        poppler-utils zbar-tools qrencode git-lfs sqlite3 xxd tcpdump \
        unzip 7zip netcat-openbsd rsync file patch less strace \
        iproute2 bind9-dnsutils whois traceroute mtr-tiny lsof socat zip zstd xz-utils \
        binutils adb libopus0 libsodium23 aria2 wget; \
    rm -rf /var/lib/apt/lists/*; \
    setcap cap_net_raw=eip /usr/bin/tcpdump; \
    getcap /usr/bin/tcpdump

# sqlite3 CLI needs a shim: Debian's binary is built against libsqlite3 3.46, but the base image
# carries a newer libsqlite3 (3.53, built for Python) in /usr/local/lib, which the loader picks
# first — the CLI then dies with "SQLite header and source version mismatch" and exits non-zero
# WITHOUT running the query (so `sqlite3 --version` alone proves nothing). Pin the CLI to the
# distro lib in a wrapper; the venv Python keeps its newer lib untouched.
RUN set -eux; \
    case "$(dpkg --print-architecture)" in \
        amd64) LIBDIR=/usr/lib/x86_64-linux-gnu ;; \
        arm64) LIBDIR=/usr/lib/aarch64-linux-gnu ;; \
        *) echo "unknown arch $(dpkg --print-architecture)"; exit 1 ;; \
    esac; \
    printf '#!/bin/sh\n# див. коментар у Dockerfile: системна libsqlite3, інакше CLI падає з mismatch\nexec env LD_LIBRARY_PATH=%s /usr/bin/sqlite3 "$@"\n' "$LIBDIR" > /usr/local/bin/sqlite3; \
    chmod 0755 /usr/local/bin/sqlite3; \
    sqlite3 :memory: 'select 42' | grep -qx 42

# Self-check: a tool layer that silently misses a binary is worse than no layer,
# because the next session finds out halfway through a task.
# sqlite3 перевіряємо РЕАЛЬНИМ запитом: --version мовчить, коли ABI бібліотеки не той.
RUN set -eux; \
    for b in pdftotext zbarimg qrencode git-lfs sqlite3 gh jq \
             unzip 7z nc rsync file patch xxd tcpdump \
             ip ss dig whois traceroute mtr lsof socat zip zstd xz strings adb aria2c wget; do \
        command -v "$b" >/dev/null || { echo "MISSING: $b"; exit 1; }; \
    done; \
    python3 -c 'import ruamel.yaml as y; print("ruamel.yaml ok")'; \
    sqlite3 :memory: 'select 42' | grep -qx 42; \
    git lfs version; pdftotext -v 2>&1 | head -1 || true; \
    unzip -v | head -1; 7z | head -3 | tail -1; nc -h 2>&1 | head -1 || true; \
    python3 -c 'import ctypes; ctypes.CDLL("libopus.so.0"); ctypes.CDLL("libsodium.so.23"); print("opus+sodium ok")'; \
    aria2c --version | head -1; wget --version | head -1

# uv є в образі (`/opt/hermes/tools/uv-<ver>-linux-<arch>/`), але не в PATH — тобто «є, але
# недоступний». Лінкуємо **обидва** бінарники: `uvx` — не аліас `uv`, а окремий файл (330 КБ),
# без нього не працює звичка `uvx ruff` / `uvx httpie`.
RUN set -eux; \
    d="$(ls -d /opt/hermes/tools/uv-*-linux-*/ 2>/dev/null | head -1)"; \
    test -n "$d"; \
    ln -sf "${d}uv"   /usr/local/bin/uv; \
    ln -sf "${d}uvx"  /usr/local/bin/uvx; \
    uv --version; uvx --version

# `DBUS_SESSION_BUS_ADDRESS=disabled:` свідомо НЕ ставимо: це не валідний адрес для libdbus
# (дає «Could not parse server address»), а джерело шуму — не qrencode, а zbarimg із власним
# dbus-кодом. Лік — прапорець `zbarimg --nodbus` у скриптах, а не змінна оточення.

# pnpm НЕ вшиваємо в образ: у 0.23 його ставить сам Hermes — `hermes pm install pnpm`
# (25 МБ, лягає в /opt/data/tools/pnpm-<версія>-<платформа>, тобто у volume даних).
# `npm install -g` не працює: глобальний prefix — /opt/hermes/tools/node-…, його немає в PATH,
# і `hermes pm doctor` все одно показує «not installed» (pm веде власний реєстр).
# Тому: один раз на хост після деплою → `hermes pm install pnpm`.

# Патч cron/jobs.py БІЛЬШЕ НЕ ПОТРІБЕН (перевірено 20.11 на 0.23.2).
# У 0.23 запис jobs.json атомарний: mkstemp_beside → fsync → os.replace, тому читач не бачить
# порожнього файла. Наш retry захищав від гонки, яку давав virtiofs (cron тепер на ext4-томі).
# Замість патчу — нагляд: cron-audit (кожні 30 хв) повідомляє, якщо jobs.json не читається.
# Старий патч лежить у patches/attic/ — на випадок повернення на 0.22.x.

# uv-cache у 1.0.0 — НЕ видаляємо: там це seed, який pm зливає в $HERMES_HOME/cache/uv
# (у 0.23.5 це був 459 МБ мертвої ваги, бо `uv` не було в PATH; тепер це робочий кеш).

# tools13: бінарники, які ми вже ставили руками посеред задачі (внутрішній вішліст — у приватних notes).
# Усі — статичні, з піном версії та sha256; у sealed venv 1.0.0 ми свідомо нічого не ставимо
# (pip там немає, і це навмисно).
#   yq      — jobs.json/config.yaml/compose без `python3 -c` на кожну перевірку
#   py-spy  — стек завислого ходу без рестарту; attach до ЧУЖОГО pid вимагає SYS_PTRACE (немає),
#             реальна межа — `py-spy record -- <своя дитина>`; пакет беремо, обіцянку не даємо
RUN set -eux; \
    arch="$(dpkg --print-architecture)"; \
    case "$arch" in \
        amd64) YQ_SHA="${YQ_SHA_AMD64}"; PS_SHA="${PYSPY_SHA_AMD64}"; \
               PS_WHL="py_spy-${PYSPY_VERSION}-py2.py3-none-manylinux1_x86_64.manylinux_2_5_x86_64.whl" ;; \
        arm64) YQ_SHA="${YQ_SHA_ARM64}"; PS_SHA="${PYSPY_SHA_ARM64}"; \
               PS_WHL="py_spy-${PYSPY_VERSION}-py2.py3-none-manylinux2014_aarch64.manylinux_2_17_aarch64.whl" ;; \
        *) echo "unsupported arch $arch"; exit 1 ;; \
    esac; \
    curl -fsSL -o /tmp/yq "https://github.com/mikefarah/yq/releases/download/v${YQ_VERSION}/yq_linux_${arch}"; \
    echo "${YQ_SHA}  /tmp/yq" | sha256sum -c -; \
    install -m 0755 /tmp/yq /usr/local/bin/yq; rm -f /tmp/yq; \
    curl -fsSL -o /tmp/pyspy.whl "https://github.com/benfred/py-spy/releases/download/v${PYSPY_VERSION}/${PS_WHL}"; \
    echo "${PS_SHA}  /tmp/pyspy.whl" | sha256sum -c -; \
    unzip -p /tmp/pyspy.whl 'py_spy-*.data/scripts/py-spy' > /usr/local/bin/py-spy; \
    chmod 0755 /usr/local/bin/py-spy; rm -f /tmp/pyspy.whl; \
    yq --version; py-spy --version

# DoH-стаб: локальний DNS (127.0.0.1:53), що ходить до провайдерів по HTTPS.
# Навіщо: звичайні DNS-запити провайдер бачить відкритим текстом. ControlD лишається на маці
# для браузера; контейнер має власний шифрований шлях і не залежить від резолвера хоста.
# Сервіс s6 — щоб стаб жив до hermes і піднімався сам після падінь (compose dns: 127.0.0.1).
# У `network_mode: host` :53 займає резолвер хоста — тоді стаб тихо чекає (див. main() у doh_stub.py),
# а не крашиться в цикл рестартів s6.
# Self-test: кожен тул перевіряється справжньою дією (див. canary.sh), у CI — від uid 10000.
COPY canary.sh /usr/local/bin/canary.sh
RUN chmod 0755 /usr/local/bin/canary.sh

COPY dns/doh_stub.py /opt/hermes-dns/doh_stub.py
COPY scripts/verify-image-tools.sh /usr/local/bin/verify-image-tools.sh
COPY scripts/hermes-image-info /usr/local/bin/hermes-image-info
COPY scripts/localui-boot.sh /usr/local/bin/localui-boot.sh
RUN set -eux; \
    chmod 755 /opt/hermes-dns/doh_stub.py /usr/local/bin/verify-image-tools.sh /usr/local/bin/hermes-image-info /usr/local/bin/localui-boot.sh; \
    mkdir -p /etc/s6-overlay/s6-rc.d/doh-stub/dependencies.d; \
    printf 'longrun\n' > /etc/s6-overlay/s6-rc.d/doh-stub/type; \
    printf '#!/command/with-contenv sh\nexec python3 /opt/hermes-dns/doh_stub.py\n' > /etc/s6-overlay/s6-rc.d/doh-stub/run; \
    chmod 755 /etc/s6-overlay/s6-rc.d/doh-stub/run; \
    : > /etc/s6-overlay/s6-rc.d/user/contents.d/doh-stub; \
    python3 -c 'import ast; ast.parse(open("/opt/hermes-dns/doh_stub.py").read()); print("doh_stub: ast ok")'

# doh-wait: oneshot перед main-hermes — чекає, поки doh-stub СПРАВДІ слухає 127.0.0.1:53.
# Залежність лише на запуск run цього не гарантує: стартове DNS-вікно ловили на всіх хостах
# («Temporary failure in name resolution» у перші секунди). Fail-open: чекаємо ≤15 с і йдемо
# далі (у gateway свої ретраї), тож гірше не стає. Сервіс doh-stub мусить існувати — падаємо на збірці.
RUN set -eux; \
    test -d /etc/s6-overlay/s6-rc.d/main-hermes || { \
      echo "s6: немає сервісу main-hermes — апстрім змінив layout, онови залежність" >&2; exit 1; }; \
    test -d /etc/s6-overlay/s6-rc.d/doh-stub || { \
      echo "s6: немає сервісу doh-stub — онови readiness-хук" >&2; exit 1; }; \
    mkdir -p /etc/s6-overlay/s6-rc.d/doh-wait/dependencies.d; \
    printf 'oneshot\n' > /etc/s6-overlay/s6-rc.d/doh-wait/type; \
    printf '#!/command/with-contenv sh\n# чекаємо реальний LISTEN 127.0.0.1:53 від doh-stub (до 15 с, fail-open)\ni=0\nwhile [ "$i" -lt 75 ]; do\n  ss -lnt 2>/dev/null | grep -q ":53 " && exit 0\n  i=$((i+1)); sleep 0.2\ndone\nexit 0\n' > /etc/s6-overlay/s6-rc.d/doh-wait/up; \
    chmod 755 /etc/s6-overlay/s6-rc.d/doh-wait/up; \
    : > /etc/s6-overlay/s6-rc.d/doh-wait/dependencies.d/doh-stub; \
    : > /etc/s6-overlay/s6-rc.d/user/contents.d/doh-wait; \
    mkdir -p /etc/s6-overlay/s6-rc.d/main-hermes/dependencies.d; \
    : > /etc/s6-overlay/s6-rc.d/main-hermes/dependencies.d/doh-wait; \
    test -e /etc/s6-overlay/s6-rc.d/main-hermes/dependencies.d/doh-wait

# LocalUI (:8787) живе на томі, не в образі, тому сервіс не longrun, а oneshot-хук:
# на старті контейнера кличемо канонічний сторож зі тому (єдине джерело правди) і одразу
# відчіплюємось — інакше s6 чекав би до 45 с і затримував gateway. Без коду на томі — тихо виходимо.
RUN set -eux; \
    mkdir -p /etc/s6-overlay/s6-rc.d/localui-boot; \
    printf 'oneshot\n' > /etc/s6-overlay/s6-rc.d/localui-boot/type; \
    printf '#!/command/with-contenv sh\nexec sh /usr/local/bin/localui-boot.sh\n' > /etc/s6-overlay/s6-rc.d/localui-boot/up; \
    chmod 755 /etc/s6-overlay/s6-rc.d/localui-boot/up; \
    : > /etc/s6-overlay/s6-rc.d/user/contents.d/localui-boot

# Місце для бібліотек, яких немає в sealed venv 1.x: ставимо `uv pip install --target /opt/hermes/pylib`,
# скрипти скілів додають цю теку в sys.path ЛИШЕ якщо вона існує. Порожня — нічого не тягне.
RUN mkdir -p /opt/hermes/pylib

# pysmb + smbprotocol (tools20): 28.12.2026 ставив руками в контейнері, щоб читати SMB-шару
# роутера (SSD512: /entware, /jffs_backup) — у sealed venv їх немає. Дешевше вшар, ніж щоразу
# pip install у --user. Перевірка — імпортом із тим самим sys.path, що роблять скрипти.
RUN set -eux; \
    uv pip install --target /opt/hermes/pylib --python /opt/hermes/.venv/bin/python pysmb smbprotocol; \
    /opt/hermes/.venv/bin/python -c 'import sys; sys.path.insert(0, "/opt/hermes/pylib"); import smb, smbclient, smbprotocol; print("pylib: pysmb+smbprotocol ok")'

# local-knowledge: bundled-плагін (kind backend → Hermes вантажить його без запису в
# plugins.enabled) + копія notes_index.py поруч. Порядок пошуку індексу: LOCAL_KNOWLEDGE_INDEX →
# /opt/data/scripts/notes_index.py (том, хот-фікс без перезбірки) → вбудована копія. Так
# notes_search їде з образом на будь-який інстанс; том, якщо є, має пріоритет.
COPY local-knowledge/ /opt/hermes/plugins/local-knowledge/
RUN set -eux; \
    chmod 755 /opt/hermes/plugins/local-knowledge/notes_index.py; \
    cd /opt/hermes && /opt/hermes/.venv/bin/python -m py_compile \
        /opt/hermes/plugins/local-knowledge/__init__.py \
        /opt/hermes/plugins/local-knowledge/notes_index.py; \
    cd /opt/hermes && /opt/hermes/.venv/bin/python -c 'from pathlib import Path; from hermes_cli.plugins_manifest import parse_manifest_file, manifest_key; from hermes_cli.plugins_discovery import gate_manifest; p=Path("/opt/hermes/plugins/local-knowledge"); m=parse_manifest_file(p/"plugin.yaml", p, "bundled", ""); assert m and m.kind=="backend" and m.name=="local-knowledge", m; g=gate_manifest(m, set(), set(), frozenset()); assert g.action=="load_now", g; print("local-knowledge manifest ok:", manifest_key(m), g.action)'

# senior-advisor: bundled-плагін (kind backend → вантажиться без plugins.enabled) — тул ask_senior:
# сильна модель на чистий контекст за дешевим Jev-гейтом. Тулсет senior_advisor (не в
# known_plugin_toolsets → auto-on на всіх платформах за замовчуванням). Мережеві виклики — на
# хості (ключ OpenCode Go з /opt/data/.env), тому канарейка перевіряє лише офлайн-шлях.
COPY senior-advisor/ /opt/hermes/plugins/senior-advisor/
RUN set -eux; \
    cd /opt/hermes && /opt/hermes/.venv/bin/python -m py_compile \
        /opt/hermes/plugins/senior-advisor/__init__.py; \
    cd /opt/hermes && /opt/hermes/.venv/bin/python -c 'from pathlib import Path; from hermes_cli.plugins_manifest import parse_manifest_file, manifest_key; from hermes_cli.plugins_discovery import gate_manifest; p=Path("/opt/hermes/plugins/senior-advisor"); m=parse_manifest_file(p/"plugin.yaml", p, "bundled", ""); assert m and m.kind=="backend" and m.name=="senior-advisor", m; g=gate_manifest(m, set(), set(), frozenset()); assert g.action=="load_now", g; print("senior-advisor manifest ok:", manifest_key(m), g.action)'

# Локальні патчі до ядра (patches/*.patch, -p1 відносно /opt/hermes). Застосовуються під час
# збірки: --check валить білд на розбіжності з апстрімом, ast+grep ловлять «застосувалось, але
# не туди». Список — у /etc/hermes-image-patches.txt (видно в інвентарі). Патчі, що вже прийшли
# в апстрім, видаляти (правило в patches/README.md).
COPY patches/ /tmp/image-patches/
RUN set -eux; \
    cd /opt/hermes; \
    : > /etc/hermes-image-patches.txt; \
    for p in /tmp/image-patches/*.patch; do \
        [ -e "$p" ] || continue; \
        git apply --check -p1 "$p"; \
        git apply -p1 "$p"; \
        basename "$p" >> /etc/hermes-image-patches.txt; \
    done; \
    test -s /etc/hermes-image-patches.txt; \
    /opt/hermes/.venv/bin/python -c "import ast; [ast.parse(open('/opt/hermes/cron/'+f).read()) for f in ('jobs.py','executions.py','extra_fire.py')]"; \
    /opt/hermes/.venv/bin/python -c "import ast; ast.parse(open('/opt/hermes/persistence/sqlite/authority/_admission_media.py').read())"; \
    /opt/hermes/.venv/bin/python -c "import ast; [ast.parse(open('/opt/hermes/'+f).read()) for f in ('persistence/sqlite/authority/admissions.py','persistence/authority/admissions.py','gateway/session_ingress_media.py')]"; \
    grep -q EXECUTION_RETENTION_DAYS /opt/hermes/cron/executions.py; \
    grep -q 'anchor: Optional\[str\] = None' /opt/hermes/cron/jobs.py; \
    grep -q 'anchor=self.next_run' /opt/hermes/cron/jobs.py; \
    grep -q '_parse_aware(anchor)' /opt/hermes/cron/extra_fire.py; \
    grep -q 'anchor=job.get' /opt/hermes/cron/extra_fire.py; \
    grep -q _history_mentions_chunked /opt/hermes/persistence/sqlite/authority/_admission_media.py; \
    grep -q 'PRAGMA query_only' /opt/hermes/persistence/sqlite/authority/_admission_media.py; \
    grep -q _history_mentions_changed /opt/hermes/persistence/sqlite/authority/_admission_media.py; \
    grep -q msg_changes /opt/hermes/persistence/sqlite/authority/_admission_media.py; \
    grep -q 'after_seq' /opt/hermes/gateway/session_ingress_media.py; \
    grep -q 'released: int | None = None' /opt/hermes/persistence/authority/admissions.py; \
    grep -q 'media change trigger missing' /opt/hermes/persistence/sqlite/authority/_admission_media.py; \
    rm -rf /tmp/image-patches

# Пари «пакет → бінарник» і регресійні проби: збірка падає, якщо зламався не тул, а сама проба.
RUN /usr/local/bin/verify-image-tools.sh

# Тег, коміт і дата змінюються щоразу — тому ARG стоять ТУТ, після важких шарів:
# інакше кожна збірка інвалідовує кеш apt і починається з нуля.
ARG BUILD_TAG=dev
ARG BUILD_COMMIT=unknown
ARG BUILD_DATE=unknown

# Inventory layer: what exactly is inside, in a form you can diff between two tags.
LABEL org.opencontainers.image.title="hermes-image" \
      org.opencontainers.image.description="Hermes Agent runtime (pinned base) plus ops tools" \
      org.opencontainers.image.source="https://github.com/pragmatrans/hermes-image" \
      org.opencontainers.image.version="${BUILD_TAG}" \
      org.opencontainers.image.base.name="${BASE}" \
      com.pragmatrans.hermes.base="${BASE}" \
      com.pragmatrans.hermes.build-tag="${BUILD_TAG}"

RUN set -eux; \
    { \
      echo "# base: ${BASE}"; \
      echo "# build tag: ${BUILD_TAG}"; \
      echo "# build commit: ${BUILD_COMMIT}"; \
      echo "# built at: ${BUILD_DATE}"; \
      echo; \
      echo "== dpkg (ops tools) =="; \
      dpkg-query -W -f='${Package} ${Version}\n' \
          poppler-utils zbar-tools qrencode git-lfs sqlite3 xxd tcpdump unzip 7zip \
          netcat-openbsd rsync file patch less strace iproute2 bind9-dnsutils whois traceroute mtr-tiny \
          lsof socat zip zstd xz-utils binutils adb libopus0 libsodium23 aria2 wget \
          2>/dev/null || true; \
      echo; \
      echo "== pylib =="; \
      ls -1 /opt/hermes/pylib 2>/dev/null || true; \
      echo; \
      echo "== python venv =="; \
      /opt/hermes/.venv/bin/python -m pip freeze 2>/dev/null | sort \
        || uv pip list --python /opt/hermes/.venv/bin/python 2>/dev/null | sort || true; \
      echo; \
      echo "== local patches =="; \
      cat /etc/hermes-image-patches.txt 2>/dev/null || echo "(none)"; \
      echo; \
      echo "== bundled plugin: local-knowledge =="; \
      ls -l /opt/hermes/plugins/local-knowledge 2>/dev/null || true; \
      sha256sum /opt/hermes/plugins/local-knowledge/notes_index.py 2>/dev/null || true; \
      echo; \
      echo "== bundled plugin: senior-advisor =="; \
      ls -l /opt/hermes/plugins/senior-advisor 2>/dev/null || true; \
      sha256sum /opt/hermes/plugins/senior-advisor/__init__.py 2>/dev/null || true; \
      echo; \
      echo "== hermes =="; \
      /opt/hermes/bin/hermes --version 2>/dev/null || true; \
    } > /etc/hermes-tools.txt; \
    test -s /etc/hermes-tools.txt; \
    grep -q '== dpkg' /etc/hermes-tools.txt