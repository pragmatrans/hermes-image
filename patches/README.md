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

### 0003-media-mentions-chunked-race.patch (tools21–24, 01.01.2027; зведено 01.01 під базу v1.1.3)

Був трьома патчами (0003 chunked-скан + 0004 UPDATE-гонка + 0005 fail-closed guard) — зведено в один,
бо upstream v1.1.3 переписав `history_mentions()` (прибрав chunked-шлях, лишив один read-snapshot).
У v1.1.3 знову лише гілка `holder._read_ctx()`: у DELETE-режимі (а у нас `state.db` — delete і на
маку, і на VPS) це writer-конект під writer-мутексом на весь холодний скан (10 с на 233–559 МБ).
Тому:

- `persistence/sqlite/authority/_admission_media.py`: не-WAL шлях — приватний read-only конект
  (`file:…?mode=ro`, `PRAGMA query_only=ON`), watermark `max(id)` + скан батчами по 500
  (`_history_mentions_chunked`) без writer-мутекса (WAL/read_only лишаються на snapshot upstream).
  Плюс UPDATE-guard: `msg_changes(seq AUTOINCREMENT, msg_id)` + тригер
  `messages_media_change AFTER UPDATE OF id, content ON messages` (INSERT ловить `after_id`, DELETE
  нічого не додає; лог не чиститься); `history_mentions()` повертає `(watermark, mentioned, seq0)`
  (WAL/read-only → `seq0=None`); `unheld_media(..., after_seq=, release=)` під writer-локом
  перевіряє `_history_mentions_changed` (CROSS JOIN `msg_changes` → `messages`), виконує
  `release(candidates, held)` (анлінки) ВСЕРЕДИНІ тієї ж `BEGIN IMMEDIATE` транзакції; перед
  `after_seq`-гілкою fail-closed перевірка тригера в `sqlite_master` (нема → кеш скинуто,
  `RuntimeError('media change trigger missing: messages_media_change')`).
- `persistence/sqlite/authority/admissions.py` + `persistence/authority/admissions.py`: прокидання
  нових параметрів; `UnheldMedia.released: int | None = None`; докстрінги.
- `gateway/session_ingress_media.py::release_unheld_media`: `(last_id, seen, seq0)`, `after_seq=seq0`,
  callback `release` (identities + `_unlink_unheld`) — анлінки до COMMIT.

**Тест (копія VPS state.db, 559 МБ):** перший виклик створює table+trigger; `UPDATE timestamp` не
логується; `UPDATE content` після seq0 → рядок логу; `unheld_media(after_seq=0)` бачить оновлений ref
як held, чистий — candidate; callback бачить `in_transaction=True`; `DROP TRIGGER` → RuntimeError,
`release` не викликано, кеш скинуто, наступний `history_mentions` самолікує тригер; два паралельні
release-потоки — ok; порожня база — wm=0/seq0=0; chunked == snapshot по множині згадок.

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
