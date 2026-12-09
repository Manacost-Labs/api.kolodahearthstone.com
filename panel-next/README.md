# HS Data Panel — Next.js

Новый интерфейс всей панели: каталоги, редактор карт, переводы Wiki, статистика, надёжность сбора, управление источниками и API-токены. Оформление — тема `vercel` библиотеки VaryloUI (тёмный режим по умолчанию, светлый и системный в меню аккаунта); прежние параметры адресов сохраняются.

## Границы миграции

Next.js / React / TypeScript обслуживают интерфейс и серверный relay `/api/panel`. Существующие PHP/FastAPI операции остаются владельцами данных, SQL, правил валидации, CSRF, лимитов, расписаний и одноразового выпуска токенов. Схемы БД не меняются.

`panel/next-data.php` экспортирует явный JSON-контракт версии 1. Реестр аналитики возвращает только названия и параметры. Сервер Next передаёт в фиксированный адаптер только cookie `koloda_admin`; credentials API, OAuth и DB остаются в PHP. Все ответы с данными закрыты сессией и используют `private, no-store`. POST дополнительно проверяет Origin и существующий CSRF. Секрет выпущенного токена хранится только в состоянии страницы.

Чистые модели свежести и классификации парсеров копируются при сборке из существующих проверенных JS-модулей; менять определения метрик независимо от backend не следует.

## Разработка и проверки

Требуется Node.js >=22.13. Установка: `npm ci`; полный gate: `npm run check`. Сборка не обращается к API за данными или внешними шрифтами. `make check` в корне включает этот gate.

Gate начинается с `prettier --check` и `biome lint --error-on-warnings`; `npm run format` исправляет форматирование. Оболочка (AppShell, Sidebar, меню аккаунта) и элементы управления (Select, SegmentedControl, Tabs, Pagination, Badge, EmptyState, Skeleton) — исходники VaryloUI в `components/varylo-ui/` (см. README там; lint и prettier эту папку пропускают). Токены приложения в `app/globals.css` повторяют палитру Vercel, значения форматирует только `lib/format.ts`, общие элементы лежат в `components/ui.tsx` (подробнее — `panel/docs/ADMIN_UI.md`). Шрифт Inter хранится в `public/fonts/inter.woff2` как подмножество (латиница, кириллица, пунктуация); полный исходник — `fonts-src/inter.ttf`, пересборка — `scripts/subset-inter.sh` (нужны `fonttools` и `brotli`).

HTTP-интеграционные тесты сами запускают standalone Next и локальный fixture на временных портах. Браузерные проверки используют отдельный Chromium, фиксированные тестовые порты и вымышленные данные; реальные токены и парсеры не запускаются.

Навигация: `/` без `action` и без параметров каталога — обзор; каталог — `/?action=list…` и любой адрес с его параметрами (`lib/navigation.ts`, `panelAction`). Страница «Источники данных» — `/?action=sources&tab=list|costs|runs` (`components/sources/`); старые `?action=parsers` и `?action=analytics&stats=overview|providers` перенаправляются на неё с сохранением параметров. `tests/ux-browser.mjs` считает клики от `/` и проверяет четыре группы меню, старые адреса и Ctrl+K.

Каталог сохраняет ввод и результаты при обновлении фильтров; явные переходы по страницам добавляются в историю, поиск и вид заменяют текущий адрес. Шапка находится в layout, а возвращение через её ссылку «Каталог» восстанавливает адрес и прокрутку. Предпочтение вида записывается в отдельную cookie `hs_catalog_view`; параметр `view` в адресе имеет приоритет.

Картинки каталога (`components/Artwork.tsx`) проверяет `tests/artwork-browser.mjs`: `PANEL_TEST_ORIGIN=http://127.0.0.1:4180 node tests/artwork-browser.mjs` (нужен fixture-сервер, `playwright-cli` или `PLAYWRIGHT_CLI`; свои порты — `PANEL_FIXTURE_PORT` и `PANEL_BACKEND_ORIGIN`). Картинки отдаёт `page.route`, внешняя сеть закрыта. Сценарий проверяет, что ниже первого экрана работающие картинки видны, при 404 первой ссылки берётся вторая, при 404 всех — «Нет изображения», медленная картинка (3 с) сначала шиммер, а смена страницы не оставляет старого «Нет изображения»; снимки — в `/tmp/koloda-artwork-browser` (или `PANEL_QA_OUTPUT`).

Для проверки гонок и возврата в каталог включить задержку fixture: `PANEL_FIXTURE_DELAY_MS=650 node tests/fixture-server.mjs`. После запуска локальной панели выполнить `PANEL_TEST_ORIGIN=http://127.0.0.1:4180 node tests/catalog-browser.mjs`; нужен установленный `playwright-cli` или путь к его wrapper в `PLAYWRIGHT_CLI`. Проверка допускает только localhost, блокирует внешние изображения и проверяет поиск, быстрые фильтры, историю, три вида, возврат фокуса, прокрутку, ширины 320–1440 и reduced motion. Снимки сохраняются в `/tmp/koloda-panel-ux-browser` (или `PANEL_QA_OUTPUT`). Так же запускается `tests/ux-browser.mjs`: группы навигации, просроченный запуск источника, пустой результат поиска, действия редактора (липкое сохранение, отдельное удаление, возврат фокуса), поиск и сохранение переводов Wiki. Он проверяет роли, подписи и видимый текст, а у сохранения переводов — тело запроса.

Подсказки названия карты («Статистика карты», `components/stats/CardNameSuggest.tsx`, `lib/card-suggest.ts`): от 2 символов поле ищет в публичном `GET /api/v1/card-catalog?q=` (тот же origin, `credentials: 'omit'`, пауза 200 мс, устаревший запрос отменяется), одна подсказка на русское имя; в поле и в статистику подставляется русское имя — под ним лежит ~99 % истории карт. Это combobox по WAI-ARIA (`role=combobox`/`listbox`, стрелки, Enter, Escape, число подсказок объявляется в `role=status`); при ошибке API поле работает как раньше (ввод + Enter). На пустой странице под полем — подсказка и примеры-ссылки. Юнит-тесты — `tests/card-suggest.test.ts`; браузерный сценарий — `PANEL_TEST_ORIGIN=http://127.0.0.1:4180 node tests/card-suggest-browser.mjs` (каталог отвечает `page.route`, снимки — в `/tmp/koloda-card-suggest-browser` или `PANEL_QA_OUTPUT`).

Язык карт (`?lang=`, `components/useCardLocale.ts`, `lib/card-locale.ts`) проверяет `tests/card-locale-browser.mjs`: `PANEL_TEST_ORIGIN=http://127.0.0.1:4180 node tests/card-locale-browser.mjs` (fixture из `tests/fixture-server.mjs`, нужен `playwright-cli` или `PLAYWRIGHT_CLI`). Публичный `/api/v1/card-catalog/**` отвечает фикстурами из `tests/fixtures/card-locale/` через `page.route` (счётчик запросов, пул не больше 6, без cookie), внешние https заблокированы; раздел «Стандарт / Вольный» содержит BE_036. Сценарий проверяет переключатель, URL и перезагрузку, `localStorage`, фильтр, страницу, вид и сброс, fallback, 404, 500 с «Повторить», кэш и ширину 390; снимки — в `/tmp/koloda-card-locale-browser` (или `PANEL_QA_OUTPUT`). `PANEL_LOCALE_LIVE=1` проксирует на `https://api.kolodahearthstone.com` только GET BE_036 (реальные тексты для снимков; остальное — фикстуры). Юнит-тесты — `tests/card-locale.test.ts` и `tests/card-text.test.ts`. Картинка карты в «Карточках» и «Таблице» следует языку (`withRender` в `Catalog.tsx`): в русском запрос `ruRU` делает только запись без картинки панели (`useRowLocales(rows, lang, needsRussian)`), «Плитки» запросов за картинкой не делают. Сценарий проверяет `src` картинок во всех языках, fallback с картинкой, переключение туда и обратно и 390 px.

Карточка карты (`components/CardInspector.tsx`, `lib/card-detail.ts`, стили — `components/inspector.css`): группы «Основное», «Параметры», «Текст», «Идентификаторы», «Ещё»; названия наборов, механик и школ — `lib/card-labels.ts`, типов, рас и редкости — `lib/format.ts`. Сырой код, которого нет в словаре, в бейдж не попадает, а выводится в «Идентификаторах». `tests/card-labels.test.ts` сверяет словари со снимком значений каталога `tests/fixtures/card-vocabulary.json` (при появлении нового набора или механики тест падает: добавьте русское название).

Список «Все источники» (`components/sources/`, правила — `lib/sources-view.ts`, юнит-тесты `tests/sources-view.test.ts`) проверяет `tests/sources-browser.mjs`: `PANEL_TEST_ORIGIN=http://127.0.0.1:4180 PANEL_FIXTURE_ORIGIN=http://127.0.0.1:18768 node tests/sources-browser.mjs` (fixture-сервер с модулем `sources`, `playwright-cli`; снимки — в `/tmp/koloda-sources-browser` или `PANEL_QA_OUTPUT`, своя сессия — `PLAYWRIGHT_SESSION`). Сценарий на фикстурах проверяет строки, итоги, видимый текст без служебных слов, цвета статусов, фильтры в адресе, порядок, панель подробностей, заголовки вкладок, ошибку модуля и отсутствие горизонтальной прокрутки на 1440 и 390.

Для ручной локальной проверки:

```sh
node tests/fixture-server.mjs
# В другом терминале:
PANEL_BACKEND_ORIGIN=http://127.0.0.1:18768 PANEL_PUBLIC_ORIGIN=http://127.0.0.1:4180 npm start
```

Для браузерного regression набора запустить отдельный Chromium с CDP на `127.0.0.1:18766`, затем `node tests/browser.mjs`. Он устанавливает только тестовую сессию, блокирует внешние HTTPS-запросы и проверяет модуль статистики с ошибкой 502 (сообщение, «Обновить», меню), поиск, страницы, модальные окна/фокус, боковую панель деталей строки статистики (клик по строке и кнопка-название с клавиатуры, Escape и ×, возврат фокуса на строку, на 390 панель во всю ширину без горизонтальной прокрутки страницы), мобильные размеры, статистику, подтверждения и тестовые мутации. Скриншоты по умолчанию сохраняются в `/tmp/koloda-next-browser-qa`; путь задаётся `PANEL_QA_OUTPUT`.

### Смоук статистики и live-фикстура

`tests/analytics-smoke.test.mjs` (входит в `npm run test:http`) открывает `/?action=analytics&stats=<ключ>` для каждого из 13 модулей: ответ 200, заголовок модуля, нет экрана «Сервер данных панели не ответил». Отдельно проверены `stats=card` без параметров, `stats=card&q=…` (кнопка инспектора) и модуль с ошибкой 502 (`fixture_fail=1`) внутри страницы.

Реестр fixture — снимок `tests/fixtures/analytics-registry.json` из `analytics_module_registry()`. `panel/tests/analytics_registry_snapshot_test.php` (запускается в `make panel-check`) падает, если PHP-реестр ушёл вперёд; обновить: `php panel/tests/analytics_cli.php --registry > panel-next/tests/fixtures/analytics-registry.json && npx prettier --write tests/fixtures`.

`PANEL_FIXTURE_ANALYTICS=live node tests/fixture-server.mjs` отдаёт реальные данные без входа владельца: `/analytics.php` берёт ответ у `php ../panel/tests/analytics_cli.php --module …` (внутренний API `127.0.0.1:18081`, нужен php; модуль `providers` без токена parser-control отвечает пустым списком), а `card_history` — с публичного `https://api.kolodahearthstone.com/api/v1/card-history/…`. Только GET, ничего не пишется. Каталоги остаются вымышленными. Тесты `test:http` в этом режиме не запускать: они рассчитаны на фикстуры.

`tests/stats-browser.mjs` запускается так же (`PANEL_TEST_ORIGIN=http://127.0.0.1:4180 node tests/stats-browser.mjs`, снимки не пишет): обходит все 13 модулей статистики на фикстурах и проверяет видимый текст (нет `past_day`, `legend`, `STANDARD`, `RANKED_`, «Записей», «Смещение»), единый вид процентов, списки меты, KPI (в том числе запасной расчёт для старого PHP), пагинацию, «Сбросить», «Статистику карты» без карты и отсутствие горизонтальной прокрутки на 1280 и 390. Для «Колод» сценарий проверяет, что у библиотеки без пустых полей нет колонок из одних «—», набор колонок одинаков на страницах 1–4 (фикстура: на первых страницах нет винрейта, на последней — ссылок), даты не длиннее двух строк, классы, источники и фильтр «Источник» по-русски, «Открыть» в одну строку на 1440 и 390 и что «Скопировать» кладёт точный код в `navigator.clipboard` и объявляет «Скопировано»; заголовки 13 модулей — без английского, кроме брендов. Код сценария выполняется в песочнице `playwright-cli run-code`, где нет `Buffer`, `setTimeout` и `process`: тело ответа — строка (SVG), пауза — `page.waitForTimeout`.

Лента истории карты (`components/CardHistory.tsx`, `lib/card-history.ts`, `historyFeed`) проверяется `tests/card-history.test.ts` и браузерным `tests/card-history-browser.mjs`: `PANEL_TEST_ORIGIN=http://127.0.0.1:4180 node tests/card-history-browser.mjs` (fixture из `tests/fixture-server.mjs`, нужен `playwright-cli` или `PLAYWRIGHT_CLI`). Ответы `/api/panel?action=card_history` подменяются через `page.route` фикстурами `tests/fixtures/card-history-*.json` (восемь версий, одна версия, две страницы, ошибка с «Повторить»); публичный `/api/v1/card-history/**` не вызывается. Сценарий проверяет даты и подписи ленты, текст без разметки, картинки «до/после», «Сравнить версии», «Показать ещё», «Изменений не было с 11.10.2026», выбор источника BG и ширину 390; снимки — в `/tmp/koloda-card-history-browser` (или `PANEL_QA_OUTPUT`).

`/` фокусирует поиск. Ctrl+K / Cmd+K открывают быстрый переход с поиском карт текущего каталога; Escape закрывает диалоги с восстановлением фокуса. Открытая карточка записи хранится в параметре `?card=` (история браузера, ссылка, перезагрузка), колонки таблицы задаёт `lib/catalog-columns.ts` для каждого каталога. `tests/browser.mjs` проверяет ссылку на карточку вне первой страницы, листание стрелками без переоткрытия диалога, колонки таблицы и поиск карты через Ctrl+K.

## Релиз и откат

Сборка создаёт `.next/standalone` вместе со static и локальными шрифтами. `scripts/deploy-panel-next.sh` размещает только этот артефакт в новом каталоге `/srv/api-kolodahearthstone/panel-next/releases/<release>`, переключает `current`, перезапускает `koloda-panel-next.service` и проверяет auth-redirect. Предыдущие релизы сохраняются. Скрипт вызывается оператором после разрешения на публикацию.

Nginx направляет только корень, `/api/panel` и `/_next/` в Node на `127.0.0.1:4181`. Отдельный PHP-адаптер слушает только `127.0.0.1:18769` и разрешает три конкретных entrypoint. Публичный `/next-data.php` закрыт. Маршруты REST, GraphQL, GitHub OAuth и media сохраняются. `/index.php` остаётся старым PHP-интерфейсом.

Порядок: полный gate; отдельный PHP-релиз с JSON-адаптером; standalone релиз; резервная копия Nginx; `nginx -t`; reload; проверка auth, API-401 и static. Не копировать `.env`, config.php, uploads, var или runtime-сессии в Next-артефакт. PHP-релиз должен сохранять production-only совместимость существующего API.

Откат: восстановить сохранённую конфигурацию Nginx, проверить её и reload. Это немедленно возвращает PHP-корень. При необходимости атомарно переключить Next `current` на предыдущий immutable релиз и restart сервиса. Не удалять releases, данные или backup.

## Проверенный этап

Перенесены все основные разделы. Типы, unit-тесты, HTTP-проверки и браузерные сценарии проходят. Проверки реальных административных мутаций production не выполняются: их контракт остаётся в существующем backend и покрыт его regression suite. Полный repository security baseline имеет существующие находки в других пакетах (orchestration и старый прототип); audit нового `panel-next` не показывает уязвимостей.

Язык карт везде (E25 S14): выбор хранится cookie `hs_card_lang` и `localStorage`; каталог без `lang` на сервере (`app/page.tsx`) перенаправляется на сохранённый язык вместе с сохранённым видом, имена до перевода — заглушка `NamePending`, а не русский текст; ссылки меню и Ctrl+K (`useLinkLang`) несут `lang`, Ctrl+K показывает имя на языке. `tests/card-locale-browser.mjs` проверяет redirect новой вкладки (без русских имён на любом кадре), меню и Ctrl+K, RU (нет cookie) и `?lang=xx`.
