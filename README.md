# hermes-image

A pin of the Hermes Agent runtime we actually run, kept in our own registry so a bad upstream
update cannot take the working version away from us.

`FROM nousresearch/hermes-agent:v1.0.2@sha256:08cb9e4a…` (the exact multi-arch image currently deployed)
plus `gh` and `jq`, which otherwise have to be installed by hand inside the container after every
migration. Config is **not** in here: `/opt/data` is a volume and config lives in git snapshots
([`hermes-config`](https://github.com/pragmatrans/hermes-config), script `scripts/zriz.sh`).

## Is this image ours? Verify before you run it

A tag is a pointer: anyone with push rights on this package can move it to different bytes.
What binds the bytes is the **digest** and the **build provenance attestation**, so verify both.

1. **Check the attestation** (`gh` ≥ 2.49):

   ```bash
   gh attestation verify oci://ghcr.io/pragmatrans/hermes-image:v1.0.2-tools15 \
     --repo pragmatrans/hermes-image
   ```

   It must exit `0` and name the signer
   `https://github.com/pragmatrans/hermes-image/.github/workflows/build.yml@refs/heads/main`,
   issuer `token.actions.githubusercontent.com`. Anything else is **not** our build.

2. **Compare the digest with the one we recorded in git** (written by CI right after the push):

   ```bash
   curl -fsSL https://raw.githubusercontent.com/pragmatrans/hermes-image/main/docs/images/v1.0.2-tools15.txt
   docker image inspect --format '{{index .RepoDigests 0}}' ghcr.io/pragmatrans/hermes-image:v1.0.2-tools15
   ```

   The two digests must match; `git log -- docs/images/` shows when and by which run the file
   was written. A tag whose recorded digest disagrees with the registry is a red flag.

3. **Ask the image itself what it is:**

   ```bash
   docker run --rm --entrypoint hermes-image-info ghcr.io/pragmatrans/hermes-image:v1.0.2-tools15
   ```

   It prints the build tag, base digest, build commit, whether the s6 dependency on `doh-stub`
   is in place, and the `pylib` state.

4. **Pin by digest when you deploy** — a tag alone is not a guarantee:

   ```yaml
   image: ghcr.io/pragmatrans/hermes-image:v1.0.2-tools15@sha256:…
   ```

### Please do not run images that fail verification

This image exists so that *our* two machines keep a working Hermes version; it is published
publicly because a public package is simpler to pull, not as a supported distribution. It comes
**as is**, with no warranty and no promise of fitness for anything.

If any step above fails — no attestation, signer is not our workflow, digest mismatch — treat the
image as untrusted and **do not run it**, especially not on a host you care about. Images built
before 12.12.2026 carry no attestation at all, so for those the only honest check is step 2 plus
your own reading of the Dockerfile. When in doubt, build from this repository yourself: the
`Dockerfile` is the whole recipe, and it pins its base by digest.

---

## Це наш образ? Перевір, перш ніж запускати

Тег — це вказівник: будь-хто з правом пушу в цей пакет може перевести його на інші байти.
Байти прив'язує **дайджест** і **атестація походження збірки**, тому перевіряти треба обидва.

1. **Атестація** (`gh` ≥ 2.49):

   ```bash
   gh attestation verify oci://ghcr.io/pragmatrans/hermes-image:v1.0.2-tools15 \
     --repo pragmatrans/hermes-image
   ```

   Має завершитись кодом `0` і назвати підписувачем
   `https://github.com/pragmatrans/hermes-image/.github/workflows/build.yml@refs/heads/main`,
   видавець `token.actions.githubusercontent.com`. Будь-що інше — **не наша збірка**.

2. **Дайджест проти записаного в git** (його пише CI одразу після пушу):

   ```bash
   curl -fsSL https://raw.githubusercontent.com/pragmatrans/hermes-image/main/docs/images/v1.0.2-tools15.txt
   docker image inspect --format '{{index .RepoDigests 0}}' ghcr.io/pragmatrans/hermes-image:v1.0.2-tools15
   ```

   Дайджести мусять збігтися; `git log -- docs/images/` покаже, коли і яким прогоном файл
   записано. Якщо записаний дайджест не збігається з реєстром — це тривожний сигнал.

3. **Спитати сам образ, що він таке:**

   ```bash
   docker run --rm --entrypoint hermes-image-info ghcr.io/pragmatrans/hermes-image:v1.0.2-tools15
   ```

   Друкує тег збірки, дайджест бази, коміт збірки, стан s6-залежності від `doh-stub` і `pylib`.

4. **Деплой — піном по дайджесту**, бо тег сам по собі нічого не гарантує:

   ```yaml
   image: ghcr.io/pragmatrans/hermes-image:v1.0.2-tools15@sha256:…
   ```

### І прохання: не запускайте образів, що не пройшли перевірку

Цей образ існує, щоб **наші дві машини** тримали робочу версію Hermes; він публічний тому, що
публічний пакет простіше тягнути, а не як підтримувана збірка для світу. Він **як є**, без
гарантій і без обіцянки придатності для чогось конкретного.

Якщо якийсь крок вище не пройшов — немає атестації, підписувач не наш workflow, дайджест не
збігся — вважайте образ недовіреним і **не запускайте його**, тим паче на хості, який вам
дорогий. Образам, зібраним до 12.12.2026, атестації не давали взагалі, тож для них чесна
перевірка — це крок 2 плюс власне читання `Dockerfile`. Якщо є сумнів — зберіть із цього
репозиторію самі: `Dockerfile` і є весь рецепт, і база в ньому піниться дайджестом.

## Contents

| | |
|---|---|
| base | `nousresearch/hermes-agent:v1.0.2@sha256:08cb9e4a747055943ab6e7d9c3940c1a622cd032e7bf2f0c63cf9afcb080158a` |
| platforms | `linux/amd64`, `linux/arm64` |
| added | `gh 2.102.0`, `jq`, `yq`, `py-spy`, `xxd`, `pdftotext`, `zbarimg`, `qrencode`, `git-lfs`, `sqlite3`, `tcpdump` (+ `cap_net_raw`), `strace`, `7z`, `aria2`, `mtr` |
| self-checks | `verify-image-tools.sh` (пари «пакет → бінарник» + регресійні проби), `hermes-image-info`, `post-deploy-check.sh`, `canary.sh` у CI |
| bundled plugin | `local-knowledge` (kind `backend`, auto-load): `notes_search` над FTS-індексом; `notes_index.py` у тій самій теці; і `senior-advisor` (kind `backend`): `ask_senior` — сильна модель на чистий контекст за Jev-гейтом (див. нижче) |
| supply chain | підпис/атестація походження (`gh attestation verify`), пін бази за дайджестом, `docs/images/<tag>.txt` як публічний слід тег → digest |
| not included | `.env`, `auth.json`, `config.yaml`, sessions — all of that is volume state; user plugins too, except the bundled `local-knowledge` and `senior-advisor` |

## Why the tool layer is here

Every one of these was installed by hand inside a running container at least once, usually in the
middle of a task. The image installs them and then **checks itself** (build fails if a binary is
missing), and the `smoke` job runs the pushed image to prove the tools and the Hermes entrypoint both
work. What goes in layers: code and tools. What never does: config, skills, plugins, cron, sessions
(all of that is the `/opt/data` volume) and secrets.

The one deliberate exception (owner decision, 26.12.2026) is the bundled `local-knowledge` plugin:
a frozen tool needed on *every* instance of this image, so it ships in `/opt/hermes/plugins/`
instead of being copied into each volume by hand.

## Bundled plugin: local-knowledge

- `/opt/hermes/plugins/local-knowledge/{plugin.yaml,__init__.py,notes_index.py}` — `notes_search`
  (`query`, `limit`, `scope`) over the SQLite FTS5/BM25 index of `/opt/data/notes`,
  `/opt/data/skills`, `/opt/data/projects`.
- `kind: backend` is intentional: a bundled backend loads without being listed in
  `plugins.enabled`. Disable it with `plugins.disabled: [local-knowledge]`.
- Lookup order for the index module: `LOCAL_KNOWLEDGE_INDEX` → `/opt/data/scripts/notes_index.py`
  (volume, hot-fix without a rebuild) → the bundled copy. The index DB is
  `/opt/data/cache/index/notes.db` (env `NOTES_INDEX_DB`), built on demand by the plugin.
- The volume copy `/opt/data/plugins/local-knowledge` (if present) still wins over the bundled one.
- `canary.sh` proves it by a real round-trip: writes a markdown fixture, queries `notes_search`
  and expects the hit.

## Bundled plugin: senior-advisor

- `/opt/hermes/plugins/senior-advisor/{plugin.yaml,__init__.py}` — tool `ask_senior` (`question`,
  `facts`): one tool-free chat completion to a stronger model (default `deepseek-v4-pro` on the
  OpenCode Go key; env `SENIOR_MODEL`, `SENIOR_BASE`, `SENIOR_GATE`).
- Cheap gate first: `jev-1.14` (`noul`) scores whether the question deserves a senior opinion
  (default threshold `0.35`); below it no strong call is made. Gate errors fail open.
- The senior sees only the brief you pass — no conversation, tools or files. Advisory only;
  calls are logged as JSONL in `/opt/data/logs/senior.jsonl` (gate, model, usage, list_cost).
- `kind: backend` → auto-loads; disable with `plugins.disabled: [senior-advisor]`.
- `canary.sh` checks the offline paths: tool registration, gate decline (no chat call), a stubbed
  call with cost/billing extraction, and the log lines.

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
