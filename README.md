# hermes-image

A pin of the Hermes Agent runtime we actually run, kept in our own registry so a bad upstream
update cannot take the working version away from us.

`FROM nousresearch/hermes-agent@sha256:e6d81ae5…` (the exact multi-arch image currently deployed)
plus `gh` and `jq`, which otherwise have to be installed by hand inside the container after every
migration. Config is **not** in here: `/opt/data` is a volume and config lives in git snapshots
([`hermes-config`](https://github.com/pragmatrans/hermes-config), script `scripts/zriz.sh`).

## Contents

| | |
|---|---|
| base | `nousresearch/hermes-agent:v0.22.7@sha256:e6d81ae52ebf6a43efa529701405509f20054ba818f179ddd748bed4f8af584c` |
| platforms | `linux/amd64`, `linux/arm64` |
| added | `gh 2.102.0`, `jq 1.7.1`, `pyyaml 6.0.3` (в venv), `pdftotext`, `zbarimg`, `qrencode`, `git-lfs`, `sqlite3` |
| not included | `.env`, `auth.json`, `config.yaml`, sessions — all of that is volume state |

## Why the tool layer is here

Every one of these was installed by hand inside a running container at least once, usually in the
middle of a task. The image installs them and then **checks itself** (build fails if a binary is
missing), and the `smoke` job runs the pushed image to prove the tools and the Hermes entrypoint both
work. What goes in layers: code and tools. What never does: config, skills, plugins, cron, sessions
(all of that is the `/opt/data` volume) and secrets.

## Tags: що означає кожен

| Тег | Що це | Для чого |
|---|---|---|
| `v0.22.7` | чиста база, без tool-шару | еталон «як у Nous», відкат |
| `v0.22.7-tools6` | tools5 + `libopus0`/`libsodium23` (голос у Discord), `aria2`, `wget` | **ціль деплою** (4.81 ГБ, патч cron живий) |
| `v0.22.7-tools5` | мережева діагностика (`ip`, `ss`, `dig`, `whois`, `traceroute`, `mtr`, `lsof`, `socat`), архіви (`zip`, `zstd`, `xz`), `strings`, `adb` | зараз на VPS; відкат після tools6 |
| `v0.22.7-tools4` | unzip/p7zip/nc/rsync/file/patch + self-check | проміжний, не деплоїти (перекритий tools5) |
| `v0.22.7-tools3` | те саме + локальний патч `cron/jobs.py` (ретрай порожнього читання) | **зараз на маку**; відкат після tools5 |
| `v0.22.7-tools2` | база + tools, робочий sqlite3 | прибрати після підтвердження tools5 |
| `v0.22.7-tools2-<YYYYMMDD>` | те саме з датою | пін на конкретну збірку |
| ~~`latest`~~ | **більше не пушиться** | деплой тільки піненним тегом |

**`v0.22.7-tools` — ЗЛАМАНИЙ, не використовувати.** У ньому CLI `sqlite3` падав з
`SQLite header and source version mismatch` (Debian-бінарник зібраний під libsqlite3 3.46, а
базовий образ несе 3.53 у `/usr/local/lib`), і `sqlite3 --version` цього **не показував**.
Замінений на `-tools2`; **тег знято з реєстру 2026-11-16** (разом із датованим `-tools-20261116`).

## Що всередині: інвентар і мітки

При збірці створюється `/etc/hermes-tools.txt` — версії apt-тулів, `pip freeze` венва й
`hermes --version`, плюс рядок `# base: <digest>`. ОСІ-мітки несуть те саме (`org.opencontainers.image.base.name`,
`com.pragmatrans.hermes.build-tag`). Тому «що змінилось між тегами» — це `diff` двох файлів:

```bash
docker run --rm --entrypoint cat ghcr.io/pragmatrans/hermes-image:v0.22.7-tools3 /etc/hermes-tools.txt
```

Smoke-джоба ганяє образ на **обох** архітектурах (`linux/amd64` і `linux/arm64` під QEMU): раніше
arm64 не перевірявся взагалі, а саме на ньому працює мак.

## Use

```bash
docker pull ghcr.io/pragmatrans/hermes-image:v0.22.7-tools2
```

Point `image:` in `docker-compose.yml` **піненним** тегом (`…:v0.22.7-tools2`), then
`docker compose up -d`. Деплой — завжди піненним тегом: `latest` рухається сам і одного дня
принесе іншу базу.

### Шаблон compose (з двома пастками, на які вже наступали)

```yaml
services:
  hermes-agent:
    # тег і дайджест: тег читається людиною, дайджест не дає підмінити вміст
    image: ghcr.io/pragmatrans/hermes-image:v1.0.2-tools14@sha256:<digest>
    container_name: hermes-agent
    restart: on-failure:3
    ulimits:
      nofile: { soft: 16384, hard: 16384 }
    volumes:
      - ./data:/opt/data          # конфіг, скіли, cron, сесії — тільки тут
      # НЕ на bind-mount, якщо хост — Docker Desktop (virtiofs): там `hermes plugins install`
      # падає [Errno 9] Bad file descriptor. На fuse ці дві теки мають бути на volume.
      - hermes_plugins:/opt/data/plugins
      - hermes_cron:/opt/data/cron
    environment:
      - HERMES_DASHBOARD=1
      - TZ=Europe/Kyiv
    command: gateway run

volumes:
  hermes_plugins:
  hermes_cron:
```

**`no-new-privileges` і `tcpdump`**: у канарці `tcpdump` перевіряється лише `getcap`, бо з
`--security-opt no-new-privileges` file-cap `cap_net_raw` не діє. Якщо в compose стоїть ця
опція — захоплення трафіку в контейнері **не працює**, і це нормально: не вмикай її «щоб
працювало», вмикай обізнано.

**Бібліотеки поза sealed venv (1.x)**: у 1.x `pip` у venv немає. Коли скілу потрібна
бібліотека, її ставлять у шар `uv pip install --target /opt/hermes/pylib`, а скрипт робить
`sys.path.insert(0, "/opt/hermes/pylib")` **лише якщо тека існує**. Порожня тека нічого не
тягне; назви й версії — рядком у `/etc/hermes-tools.txt`.

> Історично мак тягнув локальний аліас `nousresearch/hermes-agent:local-<версія>` (так було в
> старому compose). 2026-11-16 мак перейшов на прямий тег реєстру; `local-v0.22.7` лишився
> на диску як відкат.

## Mirroring a new version

1. Upgrade Hermes the usual way and confirm it actually works.
2. Read the digest of that tag:

   ```bash
   curl -s https://hub.docker.com/v2/repositories/nousresearch/hermes-agent/tags/v0.23.0 \
     | jq -r .digest
   ```

3. Actions → **build** → *Run workflow*: set `base` to
   `nousresearch/hermes-agent:v0.23.0@sha256:<digest>` **і** `tag` явно (напр. `v0.23.0-tools`).
   Пуш у `main` білд більше не запускає — з порожнім `tag` він обчислював `v<база>` і затирав
   тег, на якому стоїть прод.
4. The resulting pinned tag is the new known-good runtime slice (`latest` рухається сам).

## Why public

Public repos get unlimited Actions minutes and public GHCR packages get free storage and
transfer; private GHCR is capped at 500 MB while this image is ~1 GB. Nothing secret is inside —
the inheriting `.env`, `auth.json` and config stay on the volume.

## Tag retention

Old tags stay for **2–3 days after a switch** — they are both the rollback and the "resume from
here" point while the new layer is being tested. Only then prune, keeping the current tag and the
one before it:

```
docker image prune -a --filter "until=72h"     # or remove specific tags by hand
```

Rule of thumb: ~5 GB per tag per host, so three live tags is the ceiling before it starts to matter
on a 96 GB partition shared with everything else.
