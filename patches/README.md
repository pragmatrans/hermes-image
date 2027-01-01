# Local patches applied at image build

Ці патчі накладаються на `/opt/hermes` **під час збірки образу** (`git apply` у Dockerfile).
`/opt/hermes` у нашому runtime read-only, тож іншого способу тримати патч у контейнері немає.

## Правила

- Один патч = один файл `NNNN-<slug>.patch`, unified diff з `-p1` (шляхи відносно `/opt/hermes`).
- У Dockerfile накладання йде двома кроками: спершу `git apply --check`, потім `git apply`.
  Якщо upstream переписав функцію — **білд падає**, а не тихо віддає тег без патчу.
- Після накладання — обовʼязкова перевірка: `python3 -c "import ast; ast.parse(...)"` плюс
  `grep` за унікальним рядком, щоб «патч застосувався, але не туди» теж валив білд.
- Факт наявності патчу видно з `/etc/hermes-tools.txt` (секція `== local patches ==`) — можна
  порівнювати два теги без копання в історію.
- Коли upstream випускає власний фікс — патч видаляється, а не «лишається на всяк випадок».

## Список

### 0001-cron-executions-retention.patch (tools20, 01.01.2027)

`cron/executions.py`: `MAX_TERMINAL_EXECUTIONS` 1000 → **100000** (лише запобіжна стеля) і новe
`EXECUTION_RETENTION_DAYS = 30`; у `_prune_unlocked()` після наявного LIMIT/OFFSET-видалення
додане видалення термінальних рядків за віком (по `COALESCE(finished_at, claimed_at, started_at)`).

**Навіщо.** При ~1600 запусках/добу стеля 1000 = вікно ~15 год: `cron-audit` не бачить повних
24 год і «0 падінь за 24 год» стає хибним. Очікування: ~48k рядків/30 днів (~десятки МБ).

**Тест:** `_initialize_schema(':memory:')` + 5 рядків (старі/нові terminal, старий running) →
лишаються `new_term` і `old_running`.

### 0002-cron-interval-anchor.patch (tools20, 01.01.2027; виправлено в tools20b)

`cron/jobs.py` + `cron/extra_fire.py`: `compute_next_run(..., anchor=)` — для `kind: interval`
наступний слот рахується від **scheduled-слоту** (`anchor`), а не від часу запуску; пропущені
слоти перестрибкуються на перший майбутній кратний (без burst). `anchor` передають:
`extra_fire.claim_slot`/`settle`, `claim_job_for_fire` (дубль-occurrence), `advance_next_runs`,
`_DueJob.recompute_next()` (fast-forward/catch-up). `_advance_after_run` для interval не
перераховує слот, якщо pre-run уже поставив майбутній (лише коли він минув/відсутній).

**Правило подвійного кроку (баг tools20 → виправлено в tools20b).** Tick спершу робить
`advance_next_runs` (anchor=due-слот → наступний слот), потім `claim_slot`; якщо обидва
анкорять на вже переставлений `next_run_at`, крок подвоюється (5m→10m, 2m→4m — спостерігалось
на маку 01.01 14:10). Тому `advance_next_runs` і `claim_slot` рухають interval-слот ЛИШЕ коли
`next_run_at <= now` (due); якщо він уже в майбутньому — лишають як є. `fast_forward_missed`
теж анкориться від старого слоту (не now+interval).

**Тест:** `compute_next_run` з anchor (`12:42:56`→`12:47:56` при запуску `12:43:55.9`; 60m/180m;
пропуск 2 днів → перший майбутній кратний; DST Парижа; `cron 15 3 * * *` без змін) +
`_advance_after_run`/`claim_slot`/`settle` + симуляція tick-пайплайна: due-слот 14:03:27.76,
запуск 14:04:27.75: pre-advance → 14:08:27.76, claim_slot не зсуває, after_run не зсуває.

### 0003-admission-media-chunked-mentions.patch (tools21, 01.01.2027)

`persistence/sqlite/authority/_admission_media.py`: `history_mentions()` у не-WAL режимі більше
не йде через `holder._read_ctx()` (там лише writer-конект під in-process writer-мутексом). Замість
цього — приватний read-only конект (`file:…?mode=ro`, `PRAGMA query_only=ON`): watermark
`max(id)` одним запитом, далі скан батчами по 500 рядків (`WHERE id>? AND id<=? ORDER BY id
LIMIT 500`, autocommit, `_history_mentions_chunked`) з тим самим `instr`-тестом у Python.
WAL/read_only-холдери лишаються на старому шляху (`_read_ctx`). `unheld_media(after_id=watermark)`
під локом не змінювався — і так перевіряє лише нові рядки.

**Навіщо.** На VPS `state.db` 559 МБ: скан теплий 0.43 с, холодний 12.8 с; у DELETE-режимі скан
тримав writer-мутекс 10.5–10.8 с (5 разів за тиждень `writer mutex unavailable`, claim сесії
відкладався). Тепер writer-мутекс не задіюється; SHARED-лок SQLite на батч; writer-коміт
проходить між батчами (замір на копії: старий шлях — коміт чекав 3.87 с; chunked — 0.010–0.017 с;
макс. батч 0.13 с на холодній; семантика: 40 рефів → однакова множина 30 згадок).

**Тест:** на копії VPS-бази (скрипт у notes/чернетках мака): old `_history_mentions` ==
`_history_mentions_chunked`; `history_mentions()` з fake-холдером → watermark той самий;
cold-замір батчів; writer-коміт під час скану.

### 0004-media-mentions-update-race.patch (tools22, 01.01.2027)

Закриває UPDATE-гонку, яку лишив chunked-скан 0003 (знайдено ревʼю Claude Sonnet 5.6): рядок
`id ≤ watermark`, просканований у своєму батчі, міг отримати `UPDATE content` із media-ref після
батча — `after_id` такого не бачить (лише нові id) → медіа могли видалити попри згадку.

- `persistence/sqlite/authority/_admission_media.py`: таблиця `msg_changes(seq INTEGER PRIMARY KEY
  AUTOINCREMENT, msg_id INTEGER NOT NULL)` + тригер `messages_media_change AFTER UPDATE OF id,
  content ON messages` (INSERT не логуємо: нові id ловить `after_id`; DELETE нічого не додає;
  таблиця не чиститься — content-оновлень мало); `_ensure_media_change_log()` (writer, раз на
  db path); `history_mentions()` у non-WAL читає `seq0 = COALESCE(MAX(seq),0)` до батчів і
  повертає `(watermark, mentioned, seq0)` (WAL/read-only → `seq0=None`, там справжній snapshot);
  `_history_mentions_changed()` = той самий needle-матчер по
  `SELECT m.content FROM msg_changes c CROSS JOIN messages m ON m.id=c.msg_id WHERE c.seq>?`;
  `unheld_media(..., after_seq=, release=)`: post-check під writer-локом + `release(candidates, held)`
  ВСЕРЕДИНІ тієї самої `BEGIN IMMEDIATE` транзакції (анклінк до COMMIT).
- `persistence/sqlite/authority/admissions.py` + `persistence/authority/admissions.py`: прокидання
  нових параметрів; `UnheldMedia.released: int | None = None`; докстрінги.
- `gateway/session_ingress_media.py::release_unheld_media`: приймає `(last_id, seen, seq0)`,
  передає `after_seq=seq0` і callback `release` (identities + `_unlink_unheld`) → анлінки тепер
  до COMMIT, а не після.

**Тест (копія VPS state.db, 559 МБ):** перший виклик створює table+trigger; `UPDATE timestamp`
не логується; `UPDATE content` після seq0 → рядок логу; `unheld_media(after_seq=0)` бачить
оновлений ref як held, чистий ref — candidate; callback бачить `in_transaction=True`; DELETE не
логує; при `DROP TABLE msg_changes` → OperationalError, `release` не викликається (нічого не
видалено); `_ensure` перестворює таблицю; два паралельні release-потоки — ok; порожня база —
wm=0/seq0=0. `ast.parse` + імпорт `gateway.session_ingress_media` ок.

### 0005-media-change-trigger-guard.patch (tools23, 01.01.2027)

Друга частина ревʼю Claude: `_MEDIA_CHANGE_LOG_READY` (per-process кеш «таблиця+тригер готові»)
не має фейлити відкрито. Якщо міграція перестворить `messages`, тригер `messages_media_change`
зникає, а `msg_changes` лишається — SELECT-и працюють, UPDATE-и більше не логуються.

- `_admission_media.py::unheld_media.collect`, коли `after_seq is not None` (під writer-локом,
  перед `_history_mentions_changed`):
  `SELECT 1 FROM sqlite_master WHERE type='trigger' AND name='messages_media_change' AND
  tbl_name='messages'`; якщо нема — `_MEDIA_CHANGE_LOG_READY.discard(db_path)` і
  `raise RuntimeError('media change trigger missing: messages_media_change')` → ROLLBACK, release
  не викликається (fail closed); наступний `history_mentions` перестворює тригер (ensure).
- Тест (копія VPS state.db): baseline ок → `DROP TRIGGER` → `unheld_media(after_seq=0)` кидає
  RuntimeError, `release` не викликано, кеш очищено → `history_mentions` самолікує (тригер на
  `messages`) → потік знову працює; тригер на чужій таблиці теж відхилено (`tbl_name='messages'`).

### attic: 0001-cron-jobs-parse-retry.patch (неактивний, 0.22.x)

`cron/jobs.py`: `_parse_jobs_file` робить до 4 спроб читання з паузами 150/300/450/600 мс, якщо
файл прочитався порожнім, і лише потім здається.

**Навіщо.** Стан cron може опинитись на ФС, де `rename` не гарантує атомарності (virtiofs у
Docker Desktop на macOS, будь-яка мережева ФС). Читач ловить 0-байтний `jobs.json`, а далі йде
каскад: auto-repair читає той самий файл → падає → жоден запис не відбувається (кожен запис
починається з читання) → кожен тік падає з `Cron tick error`, доки не перезапустити контейнер.
Реальний випадок: 17.11.2026, 88 хвилин тиші, 91 помилка поспіль.

**Статус тексту.** На маку причина вже усунена фізично (стан cron переїхав на ext4-том), на VPS
ext4 і так — тобто патч є **страховкою**, а не активним лікуванням. У 0.23 запис `jobs.json`
атомарний (mkstemp→fsync→os.replace), тому патч лежить в attic. Якщо колись повернемось на
0.22.x — повернути з attic у patches/.
