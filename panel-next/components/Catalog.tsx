'use client';
import { useEffect, useRef, useState } from 'react';
import { useSearchParams } from 'next/navigation';
import { ArrowsHorizontalIcon } from '@phosphor-icons/react/dist/ssr/ArrowsHorizontal';
import { CaretDownIcon } from '@phosphor-icons/react/dist/ssr/CaretDown';
import { CaretUpIcon } from '@phosphor-icons/react/dist/ssr/CaretUp';
import { ColumnsIcon } from '@phosphor-icons/react/dist/ssr/Columns';
import { ArrowCounterClockwiseIcon } from '@phosphor-icons/react/dist/ssr/ArrowCounterClockwise';
import { SlidersHorizontalIcon } from '@phosphor-icons/react/dist/ssr/SlidersHorizontal';
import { PanelLink } from './WorkspaceNavigation';
import { useCatalogQuery } from './useCatalogQuery';
import { useCardLang, useRowLocales } from './useCardLocale';
import { LocaleMark, LocaleSwitch, NamePending } from './LocaleSwitch';
import { DropdownMenu } from './varylo-ui/navigation/DropdownMenu';
import { useScrollReach } from './useScrollReach';
import { catalogHref, catalogSort, catalogView, chipQuery, nextSort, pageSizes } from '@/lib/catalog-state';
import { countLabel, formatDay } from '@/lib/format';
import { SquaresFourIcon } from '@phosphor-icons/react/dist/ssr/SquaresFour';
import { RowsIcon } from '@phosphor-icons/react/dist/ssr/Rows';
import { MagnifyingGlassIcon } from '@phosphor-icons/react/dist/ssr/MagnifyingGlass';
import { ArrowRightIcon } from '@phosphor-icons/react/dist/ssr/ArrowRight';
import { CheckIcon } from '@phosphor-icons/react/dist/ssr/Check';
import { HeartIcon } from '@phosphor-icons/react/dist/ssr/Heart';
import { SparkleIcon } from '@phosphor-icons/react/dist/ssr/Sparkle';
import { StarIcon } from '@phosphor-icons/react/dist/ssr/Star';
import { SwordIcon } from '@phosphor-icons/react/dist/ssr/Sword';
import { TableIcon } from '@phosphor-icons/react/dist/ssr/Table';
import { XIcon } from '@phosphor-icons/react/dist/ssr/X';
import { PlusIcon } from '@phosphor-icons/react/dist/ssr/Plus';
import { Select } from './varylo-ui/forms/Select';
import { SegmentedControl } from './varylo-ui/navigation/SegmentedControl';
import { Pagination } from './varylo-ui/navigation/Pagination';
import { cardKey, matchesCard } from '@/lib/card-detail';
import {
  fallbackNote,
  missingNote,
  shownLang,
  withLangParam,
  withRender,
  type RowLocale,
} from '@/lib/card-locale';
import { showsRenders } from '@/lib/card-artwork';
import { catalogColumns, nameKey, type Cell } from '@/lib/catalog-columns';
import { categories as navigationCategories } from '@/lib/navigation';
import { normalizedCard, queryHref, entityApiBase, text } from '@/lib/model';
import type { PageData, Row } from '@/lib/types';
import { CardInspector } from './CardInspector';
import { Artwork } from './Artwork';
import { DeckTiles } from './DeckTiles';
import { EmptyState, StatusBadge, Time } from './ui';
import './catalog-table.css';

export function Catalog({
  data,
  query,
  focus = null,
}: {
  data: PageData;
  query: string;
  focus?: Row | null;
}) {
  const { pending, params, search, changeSearch, go, mode, view } = useCatalogQuery(query);
  const { lang, setLang } = useCardLang();
  const resultView = catalogView(new URLSearchParams(query).get('view'));
  // Russian is the panel's own data; only a hero, skin, pet or coin without a picture asks `ruRU` for its render.
  const renders = showsRenders(data.cardType);
  const locales = useRowLocales(
    data.records,
    lang,
    resultView === 'tiles' || !renders
      ? undefined
      : row => normalizedCard(row, data.cardType, data.tribes).images.length === 0,
  );
  const langRef = useRef(lang);
  langRef.current = lang;
  const [filtersOpen, setFiltersOpen] = useState(false);
  // The open card lives in the URL (?card=…), so it can be shared, reloaded and closed with Back.
  // history.pushState is synced by the Next router and needs no server round trip.
  const cardParam = useSearchParams().get('card') || '';
  const openedHere = useRef(false);
  const cardUrl = (key: string | null) => {
    const next = new URLSearchParams(window.location.search);
    if (key) next.set('card', key);
    else next.delete('card');
    return window.location.pathname + (next.size ? `?${next}` : '');
  };
  const setSelected = (row: Row) => {
    openedHere.current = true;
    window.history.pushState(null, '', cardUrl(cardKey(row)));
  };
  const showCard = (row: Row) => window.history.replaceState(null, '', cardUrl(cardKey(row)));
  const closeCard = () => {
    if (openedHere.current) {
      openedHere.current = false;
      // Back returns to the entry written before the card opened; the language chosen since then stays in
      // the address only: closing a card is not a choice, so the saved preference is not touched.
      const keep = langRef.current;
      window.addEventListener(
        'popstate',
        () =>
          window.history.replaceState(
            null,
            '',
            withLangParam(window.location.pathname + window.location.search, keep),
          ),
        { once: true },
      );
      window.history.back();
    } else window.history.replaceState(null, '', cardUrl(null));
  };
  const type = data.cardType;
  const filterType = params.get('card_type') || '';
  // The table's order is not a filter: «Сбросить» and the chips leave it as it is.
  const sort = catalogSort(params, type);
  const sortParams: Record<string, string> = sort
    ? { rows_sort: sort.key, rows_dir: sort.desc ? 'desc' : 'asc' }
    : {};
  const resetHref = withLangParam(
    queryHref('', {
      card_type: filterType,
      view,
      per_page: resultView === 'tiles' ? 15 : data.perPage,
      ...sortParams,
    }),
    lang,
  );
  const select = (name: string, label: string, anyLabel: string, options: Record<string, string>) => (
    <div className="filter-field">
      <span aria-hidden="true">{label}</span>
      <Select
        aria-label={label}
        size="sm"
        value={params.get(name) || ''}
        onValueChange={value => go({ [name]: value })}
        options={[
          { value: '', label: anyLabel },
          ...Object.entries(options).map(([key, optionLabel]) => ({ value: key, label: optionLabel })),
        ]}
      />
    </div>
  );
  const filterKeys = ['tier', 'creature_type', 'pool', 'duos', 'constructed_format', 'rarity', 'media'];
  const activeCount = Math.max(data.activeFilters.length, filterKeys.filter(key => params.get(key)).length);
  // The rendered result answers the submitted query, not the text still being typed.
  const resultQuery = new URLSearchParams(query).get('q') || '';
  const narrowed = activeCount > 0 || resultQuery !== '';
  const cards = data.records.map(row => normalizedCard(row, type, data.tribes));
  const columns = catalogColumns(type, data.tribes);
  // Hidden columns belong to the section they were hidden in; the first column cannot be hidden.
  const [hidden, setHidden] = useState<{ type: string; keys: string[] }>({ type: '', keys: [] });
  const hiddenKeys = hidden.type === type ? hidden.keys : [];
  const shown = columns.filter(column => !hiddenKeys.includes(column.key));
  const { scroller, reach } = useScrollReach(resultView === 'list' && cards.length > 0, type + shown.length);
  // The name in the chosen language while it loads (or when it cannot) is the panel's own name.
  const entries = new Map(cards.map(card => [card.row, locales.of(card.row)] as const));
  const entryOf = (row: Row): RowLocale => entries.get(row) ?? { state: 'panel' };
  // Russian text is always the panel's: a `ruRU` answer fetched for a missing picture changes only the picture.
  const textEntryOf = (row: Row): RowLocale => (lang === 'ru' ? { state: 'panel' } : entryOf(row));
  const nameOf = (card: (typeof cards)[number]) => {
    const entry = textEntryOf(card.row);
    return entry.state === 'ok' ? entry.value.name : card.name;
  };
  // While a translation loads the name is a shimmer: the panel's Russian name must not flash before it.
  // A failed or missing translation is not pending: it shows the panel name with its mark.
  const pendingOf = (card: (typeof cards)[number]) => textEntryOf(card.row).state === 'loading';
  // The picture in the chosen language; until the translation is there (or without one) the panel's own.
  // Cards show their arts only, whatever the language.
  const imagesOf = (card: (typeof cards)[number]) =>
    renders ? withRender(card.images, entryOf(card.row)) : card.images;
  const langOf = (row: Row) => shownLang(lang, textEntryOf(row));
  const noteOf = (row: Row) => {
    const entry = textEntryOf(row);
    if (entry.state === 'ok' && entry.value.fallback) return fallbackNote(lang);
    return entry.state === 'missing' ? missingNote : '';
  };
  const selectedIndex = cardParam ? cards.findIndex(card => matchesCard(card.row, cardParam)) : -1;
  const selected =
    selectedIndex >= 0 ? cards[selectedIndex].row : focus && matchesCard(focus, cardParam) ? focus : null;
  // `?card=` names a card this page cannot show (gone, or never existed): the inspector, which tidies `tab=history`
  // when it closes, is not open, so the address is tidied here.
  const orphanCard = cardParam !== '' && !selected;
  useEffect(() => {
    if (!orphanCard) return;
    const next = new URLSearchParams(window.location.search);
    if (!next.has('tab')) return;
    next.delete('tab');
    window.history.replaceState(null, '', window.location.pathname + (next.size ? `?${next}` : ''));
  }, [orphanCard]);
  // A header that sorts the whole section: the server orders it, the address keeps `rows_sort` and `rows_dir`.
  const ariaSort = (key: string) =>
    sort?.key === key ? (sort.desc ? ('descending' as const) : ('ascending' as const)) : ('none' as const);
  const headLabel = (sortKey: string, label: string) => (
    <button type="button" onClick={() => go(nextSort(sort, sortKey))}>
      {label}
      {sort?.key === sortKey &&
        (sort.desc ? (
          <CaretDownIcon size={12} aria-hidden="true" />
        ) : (
          <CaretUpIcon size={12} aria-hidden="true" />
        ))}
    </button>
  );
  return (
    <section className="catalog">
      <header className="page-head">
        <div>
          <h1>{data.title}</h1>
          <p>
            {data.total
              ? `${countLabel(data.total, { one: 'запись', few: 'записи', many: 'записей' })}${narrowed ? ' по запросу' : ' в разделе'}`
              : narrowed
                ? 'Нет записей по запросу'
                : 'Записей пока нет'}
          </p>
        </div>
        {['', 'minion', 'spell'].includes(type) && (
          <PanelLink className="button" href="/?action=new" prefetch={false}>
            <PlusIcon size={16} aria-hidden="true" /> Добавить карту
          </PanelLink>
        )}
      </header>
      <form
        className="catalog-filters"
        action="/"
        method="get"
        onSubmit={e => {
          e.preventDefault();
          const form = new FormData(e.currentTarget);
          go(Object.fromEntries([...form.entries()].map(([k, v]) => [k, String(v)])), true);
        }}
      >
        <div className="filter-search">
          <label className="search">
            <MagnifyingGlassIcon size={16} aria-hidden="true" />
            <input
              type="search"
              name="q"
              value={search}
              placeholder="Название, ID, DBF, текст или механика"
              aria-label="Поиск карт"
              onChange={e => changeSearch(e.target.value)}
            />
            <kbd>/</kbd>
          </label>
          <button
            type="button"
            className="button secondary filters-toggle"
            aria-expanded={filtersOpen}
            aria-controls="catalog-filter-fields"
            onClick={() => setFiltersOpen(open => !open)}
          >
            <SlidersHorizontalIcon size={16} aria-hidden="true" />
            Фильтры{activeCount ? ` · ${activeCount}` : ''}
          </button>
        </div>
        <nav className="category-tabs" aria-label="Категории каталога">
          {[['', 'Поля сражений'] as const, ...Object.entries(data.categories)].map(([key, label]) => (
            <PanelLink
              key={key || 'battlegrounds'}
              prefetch={false}
              href={withLangParam(catalogHref(query, { card_type: key, view }), lang)}
              aria-current={filterType === key ? 'page' : undefined}
            >
              {navigationCategories[key] || label}
            </PanelLink>
          ))}
        </nav>
        <div className="filter-row" id="catalog-filter-fields" data-open={filtersOpen || undefined}>
          {!['hero', 'hero_skin', 'coin', 'constructed', 'anomaly', 'quest', 'reward', 'trinket'].includes(
            filterType,
          ) &&
            select(
              'tier',
              'Уровень таверны',
              'Все уровни',
              Object.fromEntries(
                Array.from(
                  { length: filterType === 'pet' || filterType === 'darkmoon_prize' ? 4 : 7 },
                  (_, i) => [String(i + 1), 'Уровень ' + (i + 1)],
                ),
              ),
            )}
          {['', 'minion', 'spell'].includes(filterType) &&
            select('creature_type', 'Тип существа', 'Все типы', data.tribes)}
          {!['hero', 'hero_skin', 'pet', 'coin', 'timewarped', 'constructed'].includes(filterType) &&
            select('pool', 'Пул таверны', 'Любой пул', { '1': 'В пуле', '0': 'Не в пуле' })}
          {['', 'minion', 'spell'].includes(filterType) &&
            select('duos', 'Режим', 'Любой режим', { '1': 'Только дуо', '0': 'Не только дуо' })}
          {filterType === 'constructed' &&
            select('constructed_format', 'Формат', 'Стандарт + Вольный', {
              standard: 'Стандартный',
              wild: 'Вольный',
            })}
          {filterType === 'hero_skin' && select('rarity', 'Редкость', 'Любая редкость', data.rarities)}
          {['hero', 'hero_skin', 'pet', 'constructed'].includes(filterType) &&
            select('media', 'Изображения', 'Все изображения', data.mediaLabels)}
          {activeCount > 0 && (
            <PanelLink
              className="link-button filter-reset"
              prefetch={false}
              replace
              scroll={false}
              href={resetHref}
            >
              <ArrowCounterClockwiseIcon size={16} aria-hidden="true" /> Сбросить
            </PanelLink>
          )}
        </div>
      </form>
      {activeCount > 0 && (
        <div className="filter-chips" role="group" aria-label="Активные фильтры">
          {data.activeFilters.map(filter => (
            <PanelLink
              key={filter.label}
              aria-label={`Убрать фильтр «${filter.label}»`}
              prefetch={false}
              replace
              scroll={false}
              href={withLangParam(
                queryHref(chipQuery(filter.href, sort), {
                  view,
                  per_page: resultView === 'tiles' ? 15 : data.perPage,
                }),
                lang,
              )}
            >
              {filter.label} <XIcon size={12} aria-hidden="true" />
            </PanelLink>
          ))}
        </div>
      )}
      <div className="catalog-toolbar">
        <div className="catalog-summary">
          <span>
            {data.total ? (
              <>
                Показаны{' '}
                <b>
                  {data.from}–{data.to}
                </b>{' '}
                из {data.total.toLocaleString('ru-RU')}
              </>
            ) : (
              'Нет записей'
            )}
          </span>
          <span className="catalog-update" role="status">
            {pending ? 'Обновляем результаты…' : ''}
          </span>
        </div>
        {view !== 'tiles' && (
          <div className="per-page">
            <span aria-hidden="true">На странице</span>
            <Select
              aria-label="Записей на странице"
              size="sm"
              value={String(params.get('per_page') || data.perPage)}
              onValueChange={value => go({ per_page: value })}
              options={[...new Set([...pageSizes, Number(params.get('per_page') || data.perPage)])]
                .sort((a, b) => a - b)
                .map(n => ({ value: String(n), label: String(n) }))}
            />
          </div>
        )}
        <div className="locale-field">
          <span className="locale-label" aria-hidden="true">
            Язык карт
          </span>
          <LocaleSwitch className="locale-switch" lang={lang} onChange={setLang} />
        </div>
        <SegmentedControl
          className="view-switch"
          aria-label="Вид каталога"
          size="sm"
          value={view}
          onValueChange={value => mode(catalogView(value))}
          options={[
            { value: 'tiles', label: <span>Плитки</span>, icon: <RowsIcon size={16} aria-hidden="true" /> },
            {
              value: 'grid',
              label: <span>Карточки</span>,
              icon: <SquaresFourIcon size={16} aria-hidden="true" />,
            },
            { value: 'list', label: <span>Таблица</span>, icon: <TableIcon size={16} aria-hidden="true" /> },
          ]}
        />
      </div>
      {locales.failed > 0 && (
        <p className="locale-status">
          <span>
            Не удалось загрузить перевод для{' '}
            {countLabel(locales.failed, { one: 'карту', few: 'карты', many: 'карт' })}
          </span>
          <button type="button" className="link-button" onClick={locales.retry}>
            Повторить
          </button>
        </p>
      )}
      <div className="catalog-results" aria-busy={pending}>
        {!cards.length ? (
          <EmptyState
            title={narrowed ? 'Ничего не найдено' : 'В разделе пока нет записей'}
            action={
              narrowed ? (
                <PanelLink
                  className="button secondary"
                  prefetch={false}
                  replace
                  scroll={false}
                  href={resetHref}
                >
                  {resultQuery ? 'Сбросить поиск и фильтры' : 'Сбросить фильтры'}
                </PanelLink>
              ) : undefined
            }
          >
            {narrowed
              ? resultQuery
                ? `По запросу «${resultQuery}»${activeCount ? ' с выбранными фильтрами' : ''} записей нет. Проверьте написание или ищите по ID и DBF.`
                : 'С выбранными фильтрами записей нет.'
              : 'Записи появятся здесь после импорта или ручного добавления.'}
          </EmptyState>
        ) : resultView === 'tiles' ? (
          <DeckTiles
            cards={cards.slice(0, 15).map(card => ({ ...card, name: pendingOf(card) ? '' : nameOf(card) }))}
            cardType={type}
            pendingOf={pendingOf}
            onSelect={setSelected}
            langOf={card => langOf(card.row)}
          />
        ) : resultView === 'grid' ? (
          <div className="card-grid">
            {cards.map((card, index) => (
              <button
                className="card-tile"
                type="button"
                // biome-ignore lint/suspicious/noArrayIndexKey: imported rows can repeat a card_id
                key={card.id + '-' + index}
                onClick={() => setSelected(card.row)}
                aria-label={
                  [
                    pendingOf(card) ? 'название загружается' : nameOf(card),
                    noteOf(card.row),
                    card.tier && `уровень ${card.tier}`,
                    card.attack !== '' && `атака ${card.attack}`,
                    card.health !== '' && `здоровье ${card.health}`,
                  ]
                    .filter(Boolean)
                    .join(', ') + '. Открыть детали'
                }
              >
                <span className="card-art">
                  <Artwork urls={imagesOf(card)} />
                  {card.tier && (
                    <span className="card-badge card-badge--tier" title="Уровень таверны">
                      <StarIcon size={13} weight="fill" aria-hidden="true" /> {card.tier}
                    </span>
                  )}
                  {card.inPool && (
                    <span className="card-badge card-badge--pool" title="В пуле таверны">
                      <i aria-hidden="true" /> В пуле
                    </span>
                  )}
                </span>
                <span className="card-copy">
                  <strong className="card-name" lang={langOf(card.row)}>
                    {pendingOf(card) ? <NamePending /> : nameOf(card)}
                    <LocaleMark lang={lang} entry={textEntryOf(card.row)} />
                  </strong>
                  <span className="card-meta">
                    <span>{card.tribe}</span>
                    <code>{card.id}</code>
                  </span>
                </span>
                <span className="card-footer">
                  <span className="card-stats">
                    {card.attack !== '' && (
                      <span className="attack" title="Атака">
                        <SwordIcon size={15} weight="fill" aria-hidden="true" /> {card.attack}
                      </span>
                    )}
                    {card.health !== '' && (
                      <span className="health" title="Здоровье">
                        <HeartIcon size={15} weight="fill" aria-hidden="true" /> {card.health}
                      </span>
                    )}
                    {card.golden && (
                      <span className="golden" title="Есть золотая версия">
                        <SparkleIcon size={15} weight="fill" aria-hidden="true" />
                      </span>
                    )}
                  </span>
                  <span className="more">
                    Открыть <ArrowRightIcon size={14} aria-hidden="true" />
                  </span>
                </span>
              </button>
            ))}
          </div>
        ) : (
          <>
            <div className="catalog-table-tools">
              {reach.wide && (
                <p className="catalog-scroll-hint">
                  <ArrowsHorizontalIcon size={14} aria-hidden="true" /> Таблица листается вбок
                </p>
              )}
              <DropdownMenu
                placement="bottom-end"
                items={[
                  { type: 'label', label: 'Показывать колонки' },
                  ...columns.map(column => ({
                    type: 'checkbox' as const,
                    label: column.label,
                    checked: !hiddenKeys.includes(column.key),
                    onCheckedChange: (checked: boolean) =>
                      setHidden({
                        type,
                        keys: checked
                          ? hiddenKeys.filter(key => key !== column.key)
                          : [...hiddenKeys, column.key],
                      }),
                  })),
                ]}
                trigger={
                  <button type="button" className="button secondary columns-trigger">
                    <ColumnsIcon size={16} aria-hidden="true" /> Колонки
                    {hiddenKeys.length > 0 && (
                      <>
                        <span className="columns-count" aria-hidden="true">
                          −{hiddenKeys.length}
                        </span>
                        <span className="sr-only">скрыто колонок: {hiddenKeys.length}</span>
                      </>
                    )}
                  </button>
                }
              />
            </div>
            <div className="catalog-table-frame" data-more={reach.more ? '' : undefined}>
              <div
                ref={scroller}
                className="table-scroll catalog-table"
                role="region"
                // Focusable so keyboard users can scroll a table wider than the screen.
                // biome-ignore lint/a11y/noNoninteractiveTabindex: scrollable regions must be reachable by keyboard
                tabIndex={0}
                aria-label="Таблица записей"
              >
                <table>
                  <thead>
                    <tr>
                      <th scope="col" className="sticky-col" aria-sort={ariaSort(nameKey)}>
                        {headLabel(nameKey, 'Карта')}
                      </th>
                      {shown.map(column => (
                        <th
                          key={column.key}
                          scope="col"
                          className={column.numeric ? 'num' : undefined}
                          aria-sort={column.sortable ? ariaSort(column.key) : undefined}
                        >
                          {column.sortable ? headLabel(column.key, column.label) : column.label}
                        </th>
                      ))}
                    </tr>
                  </thead>
                  <tbody>
                    {cards.map((card, i) => {
                      const nameEn = text(
                        card.row.name_en || card.row.card_name_en || card.row.coin_name_en,
                        '',
                      );
                      const shownName = nameOf(card);
                      // Under a translated name the panel's Russian name; in Russian, the English one as before.
                      const second =
                        lang === 'ru' ? { value: nameEn, lang: 'en' } : { value: card.name, lang: 'ru' };
                      return (
                        // The name button is the keyboard path; a click anywhere on the row is a mouse shortcut.
                        <tr
                          // biome-ignore lint/suspicious/noArrayIndexKey: imported rows can repeat a card_id
                          key={card.id + '-' + i}
                          data-selected={selected === card.row || undefined}
                          onClick={event => {
                            if (!(event.target as HTMLElement).closest('a,button')) setSelected(card.row);
                          }}
                        >
                          <th scope="row" className="sticky-col">
                            <button type="button" className="row-title" onClick={() => setSelected(card.row)}>
                              <span className="row-thumb">
                                <Artwork urls={imagesOf(card)} />
                              </span>
                              <span className="row-name">
                                <strong lang={langOf(card.row)}>
                                  {pendingOf(card) ? <NamePending /> : shownName}
                                  <LocaleMark lang={lang} entry={textEntryOf(card.row)} />
                                </strong>
                                {!pendingOf(card) && second.value && second.value !== shownName && (
                                  <small lang={second.lang}>{second.value}</small>
                                )}
                              </span>
                            </button>
                          </th>
                          {shown.map(column => (
                            <td key={column.key} className={column.numeric ? 'num' : undefined}>
                              <CellValue cell={column.cell(card.row)} />
                            </td>
                          ))}
                        </tr>
                      );
                    })}
                  </tbody>
                </table>
              </div>
            </div>
          </>
        )}
      </div>
      {data.totalPages > 1 && (
        <div className="pagination" data-pending={pending || undefined}>
          <Pagination
            aria-label="Страницы каталога"
            pageCount={data.totalPages}
            value={data.page}
            onValueChange={page => {
              if (!pending) go({ page });
            }}
            labels={{
              previous: 'Предыдущая страница',
              next: 'Следующая страница',
              page: page => `Страница ${page}`,
            }}
          />
          <span>
            Страница {data.page} из {data.totalPages}
          </span>
        </div>
      )}
      {selected && (
        // One dialog for the whole browse session: flipping cards must not close and reopen it.
        <CardInspector
          row={selected}
          cardType={type}
          tribes={data.tribes}
          apiBase={entityApiBase(type)}
          editable={normalizedCard(selected, type, data.tribes).editable}
          position={selectedIndex >= 0 ? `${selectedIndex + 1} из ${cards.length}` : undefined}
          onPrev={selectedIndex > 0 ? () => showCard(cards[selectedIndex - 1].row) : undefined}
          onNext={
            selectedIndex >= 0 && selectedIndex < cards.length - 1
              ? () => showCard(cards[selectedIndex + 1].row)
              : undefined
          }
          onClose={closeCard}
        />
      )}
    </section>
  );
}

const emptyCell = <span className="value-empty">—</span>;

function CellValue({ cell }: { cell: Cell }) {
  switch (cell.kind) {
    case 'badge':
      return <StatusBadge label={cell.value} tone={cell.tone} />;
    case 'check':
      return cell.value ? (
        <span className="cell-check">
          <CheckIcon size={16} weight="bold" aria-hidden="true" />
          <span className="sr-only">Да</span>
        </span>
      ) : (
        emptyCell
      );
    case 'time':
      return <Time value={cell.value} relative />;
    case 'pills':
      return cell.value.length ? (
        <span className="cell-pills">
          {cell.value.map(value => (
            <StatusBadge key={value} label={value} tone="info" />
          ))}
        </span>
      ) : (
        emptyCell
      );
    case 'day':
      return cell.value ? formatDay(cell.value) : emptyCell;
    case 'code':
      return cell.value ? <code>{cell.value}</code> : emptyCell;
    default:
      return cell.value || emptyCell;
  }
}
