'use client';
import { useSearchParams } from 'next/navigation';
import { useCallback, useEffect, useId, useMemo, useRef, useState } from 'react';
import { MagnifyingGlassIcon } from '@phosphor-icons/react/dist/ssr/MagnifyingGlass';
import { SlidersHorizontalIcon } from '@phosphor-icons/react/dist/ssr/SlidersHorizontal';
import { countLabel, formatNumber, toneOf } from '@/lib/format';
import {
  accountingNotice,
  accounting,
  defaultState,
  filterRows,
  groupBySite,
  isDefaultState,
  readState,
  siteOptions,
  sortKeys,
  sortLabels,
  sortRows,
  spendLabel,
  storageLabel,
  statusOptions,
  sumKnown,
  writeState,
  type Outside,
  type SourceRow,
  type SourcesState,
  type Volume,
} from '@/lib/sources-view';
import type { AnalyticsData } from '@/lib/types';
import { KpiCard } from '../ui';
import { Button } from '../varylo-ui/basic/Button';
import { Select } from '../varylo-ui/forms/Select';
import { TextInput } from '../varylo-ui/forms/TextInput';
import { SourceDetails } from './SourceDetails';
import { SourcesGroup } from './SourcesGroup';
import { SourcesOutside } from './SourcesOutside';
import { SourcesRefresh } from './SourcesRefresh';
import { SourcesVolume } from './SourcesVolume';

// The counts of the totals are also filters: each applies the status of the same name (the counts match the list
// by construction). The money and volume cards live in the folded block «Расход и объём данных».
const kpiFilters: Record<string, string> = {
  sources: 'all',
  working: 'ok',
  attention: 'attention',
  disabled: 'disabled',
};
const sourceForms = { one: 'источник', few: 'источника', many: 'источников' };
const all = 'all';

/** The list «Источники»: the sources that need attention first, the reason in the row, groups by site folded. */
export function SourcesList({
  data,
  rows,
  initial,
  serverNow,
  outside,
  volume,
  totalCostUsd,
}: {
  data: AnalyticsData;
  rows: SourceRow[];
  initial: SourcesState;
  serverNow: number;
  /** Collectors outside the registry and the provider total; `null` while provider usage is unavailable. */
  outside: Outside | null;
  volume: Volume | null;
  totalCostUsd: number | null;
}) {
  const ids = useId();
  const [state, setState] = useState(initial);
  const stateRef = useRef(initial);
  const [openId, setOpenId] = useState<string | null>(
    // `source=<id>` opens the details of that source at once.
    initial.source && rows.some(row => row.sourceId === initial.source) ? initial.source : null,
  );
  // Groups the owner folded or unfolded by hand; the others follow the default (unfolded when they have a problem).
  const [toggled, setToggled] = useState<Record<string, boolean>>({});
  const [filtersOpen, setFiltersOpen] = useState(false);
  const shown = useRef<SourceRow | null>(null);
  // The first render uses the server's clock (same text on both sides); the browser's clock takes over after.
  const [now, setNow] = useState(serverNow);
  useEffect(() => setNow(Date.now()), []);

  // `push`: a change of the view the owner would expect «Назад» to undo (status, site); typing and order replace.
  const change = useCallback((changes: Partial<SourcesState>, push = false) => {
    const next = { ...stateRef.current, ...changes };
    stateRef.current = next;
    setState(next);
    const url = writeState(new URLSearchParams(window.location.search), next);
    const address = window.location.pathname + (url.size ? `?${url}` : '');
    if (address !== window.location.pathname + window.location.search)
      window.history[push ? 'pushState' : 'replaceState'](null, '', address);
  }, []);
  // The address is the truth: «Назад», the menu link «Источники» and Ctrl+K change it without remounting this
  // component, so the state follows `useSearchParams()` (our own pushState/replaceState land here too and match).
  const search = useSearchParams().toString();
  useEffect(() => {
    // Our own address (typing included: `readState` trims, so «Поля » must not be written back as «Поля») is not news.
    if (writeState(new URLSearchParams(search), stateRef.current).toString() === search) return;
    const next = readState(new URLSearchParams(search));
    stateRef.current = next;
    setState(next);
  }, [search]);
  // `useSearchParams()` can lag behind «Назад» for an entry we pushed ourselves, so the browser's own event is read too.
  useEffect(() => {
    const sync = () => {
      const address = window.location.search.replace(/^\?/, '');
      if (writeState(new URLSearchParams(address), stateRef.current).toString() === address) return;
      const next = readState(new URLSearchParams(address));
      stateRef.current = next;
      setState(next);
    };
    window.addEventListener('popstate', sync);
    return () => window.removeEventListener('popstate', sync);
  }, []);

  const visible = useMemo(() => sortRows(filterRows(rows, state), state.sort), [rows, state]);
  const groups = useMemo(() => groupBySite(visible, rows), [visible, rows]);
  const sites = useMemo(() => siteOptions(rows), [rows]);
  const statuses = useMemo(() => statusOptions(rows), [rows]);
  const known = useMemo(() => accounting(rows), [rows]);
  const siteValue =
    sites.find(site => [site.value, site.label].some(item => item.toLowerCase() === state.site.toLowerCase()))
      ?.value ?? (state.site ? '' : all);
  const selected = openId ? (rows.find(row => row.sourceId === openId) ?? null) : null;
  if (selected) shown.current = selected;
  const changed = !isDefaultState(state);
  const warnings = Array.isArray(data.warnings) ? data.warnings.filter(item => typeof item === 'string') : [];
  const notice = accountingNotice(warnings, volume?.missing ?? []);
  // The number on «Показать все» is the module's own count.
  const total = data.summary.find(item => item.key === 'sources');
  const allCount = typeof total?.value === 'number' ? total.value : rows.length;
  const counts = data.summary.filter(item => item.key && kpiFilters[item.key]);
  const money = data.summary.filter(item => !(item.key && kpiFilters[item.key]));
  const narrowed = Boolean(state.q || state.site || state.source);
  const hasMoney = known.cost || known.storage || Boolean(volume?.parts.length) || Boolean(outside);
  const headline = [money.find(item => item.key === 'cost_30d'), money.find(item => item.key === 'storage')]
    .filter(item => item && typeof item.value === 'string' && /\d/.test(item.value))
    .map(item => `${String(item?.label).toLocaleLowerCase('ru-RU').replace(/, \$$/, '')}: ${item?.value}`)
    .join(' · ');

  return (
    <div className="sources-list" data-cost={known.cost} data-storage={known.storage}>
      <div className="page-head">
        <div>
          <p>{data.description}</p>
        </div>
        <SourcesRefresh />
      </div>
      {notice && (
        <p role="status" className="notice sources-notice">
          {notice}
        </p>
      )}
      <section aria-labelledby={ids + '-totals'} className="sources-totals">
        <h2 id={ids + '-totals'} className="sources-section-title">
          Итоги
          <small>по всем {countLabel(rows.length, sourceForms)}, фильтры ниже на них не влияют</small>
        </h2>
        <div className="summary-grid sources-kpis">
          {counts.map(item => {
            const filter = kpiFilters[item.key ?? ''];
            const status = filter === all ? '' : filter;
            return (
              <KpiCard
                key={item.key ?? item.label}
                label={item.label}
                value={typeof item.value === 'number' ? formatNumber(item.value) : item.value}
                tone={item.tone ? toneOf(item.tone) : undefined}
                pressed={state.status === status}
                // Pressing the pressed card goes back to the other end: from «all» to the problems and the other way.
                onSelect={() =>
                  change(
                    {
                      status: state.status === status ? (status === 'attention' ? '' : 'attention') : status,
                    },
                    true,
                  )
                }
              />
            );
          })}
        </div>
      </section>
      <form
        className="sources-filters"
        role="search"
        aria-label="Фильтры источников"
        onSubmit={e => e.preventDefault()}
        data-open={filtersOpen}
      >
        <div className="sources-field sources-field--search">
          <label htmlFor={ids + '-q'}>Поиск</label>
          <TextInput
            id={ids + '-q'}
            type="search"
            size="lg"
            leftIcon={<MagnifyingGlassIcon size={16} aria-hidden="true" />}
            placeholder="Название, сайт или раздел"
            value={state.q}
            maxLength={120}
            clearable
            labels={{ clear: 'Очистить' }}
            onChange={event => change({ q: event.currentTarget.value })}
          />
        </div>
        <button
          type="button"
          className="button secondary sources-filters__toggle"
          aria-expanded={filtersOpen}
          onClick={() => setFiltersOpen(open => !open)}
        >
          <SlidersHorizontalIcon size={16} aria-hidden="true" /> Фильтры
        </button>
        <div className="sources-field sources-field--more">
          <label id={ids + '-status-label'} htmlFor={ids + '-status'}>
            Статус
          </label>
          <Select
            size="lg"
            id={ids + '-status'}
            aria-labelledby={ids + '-status-label'}
            value={state.status || all}
            onValueChange={value => change({ status: value === all ? '' : value }, true)}
            options={[
              { value: all, label: 'Все статусы' },
              { value: 'attention', label: 'Требуют внимания' },
              ...statuses,
            ]}
          />
        </div>
        <div className="sources-field sources-field--more">
          <label id={ids + '-site-label'} htmlFor={ids + '-site'}>
            Сайт
          </label>
          <Select
            size="lg"
            id={ids + '-site'}
            aria-labelledby={ids + '-site-label'}
            value={siteValue}
            placeholder="Все сайты"
            onValueChange={value => change({ site: value === all ? '' : value }, true)}
            options={[{ value: all, label: 'Все сайты' }, ...sites]}
          />
        </div>
        <div className="sources-field sources-field--more">
          <label id={ids + '-sort-label'} htmlFor={ids + '-sort'}>
            Порядок
          </label>
          <Select
            size="lg"
            id={ids + '-sort'}
            aria-labelledby={ids + '-sort-label'}
            value={state.sort}
            onValueChange={value =>
              change({ sort: sortKeys.find(key => key === value) ?? defaultState.sort })
            }
            options={sortKeys.map(key => ({ value: key, label: sortLabels[key] }))}
          />
        </div>
        <div className="sources-field sources-field--more sources-field--reset" hidden={!changed}>
          <Button type="button" variant="ghost" size="lg" onClick={() => change(defaultState)}>
            Сбросить
          </Button>
        </div>
      </form>
      <p className="sources-found" role="status">
        <strong>
          Показано {formatNumber(visible.length)} из {countLabel(allCount, sourceForms)}
        </strong>
        {narrowed && visible.length > 0 && (known.cost || known.storage) && (
          <span>
            {' '}
            · по выбранным:{' '}
            {[
              known.cost && `${spendLabel(sumKnown(visible.map(row => row.costUsd)))} за 30 дней`,
              known.storage && `данных ${storageLabel(sumKnown(visible.map(row => row.storageBytes)))}`,
            ]
              .filter(Boolean)
              .join(', ')}
          </span>
        )}
        {state.status === 'attention' && allCount > visible.length && (
          <Button type="button" variant="secondary" size="sm" onClick={() => change({ status: '' }, true)}>
            Показать все {formatNumber(allCount)}
          </Button>
        )}
        {state.status === '' && !narrowed && (
          <Button
            type="button"
            variant="secondary"
            size="sm"
            onClick={() => change({ status: 'attention' }, true)}
          >
            Только требуют внимания
          </Button>
        )}
      </p>
      {visible.length === 0 ? (
        <div className="empty sources-empty">
          <strong>
            {state.status === 'attention' && narrowed
              ? 'Среди требующих внимания ничего нет'
              : 'Ничего не найдено'}
          </strong>
          <p>
            {state.status === 'attention' && narrowed
              ? 'Поищите среди всех источников.'
              : 'Измените поиск или сбросьте фильтры.'}
          </p>
          {state.status === 'attention' && narrowed && (
            <Button type="button" variant="secondary" onClick={() => change({ status: '' }, true)}>
              Искать среди всех
            </Button>
          )}
          <Button type="button" variant="secondary" onClick={() => change(defaultState, true)}>
            Сбросить
          </Button>
        </div>
      ) : (
        <div className="sources-groups">
          <div className="sources-head" aria-hidden="true">
            <span>Источник</span>
            <span>Статус и причина</span>
            <span>Обновления</span>
            <span>Как часто</span>
            {known.cost && <span>Расход за 30 дней</span>}
            {known.storage && <span>Объём</span>}
          </div>
          {groups.map(group => (
            <SourcesGroup
              key={group.key}
              group={group}
              expanded={toggled[group.key] ?? (group.attention > 0 || narrowed)}
              onToggle={() =>
                setToggled(previous => ({
                  ...previous,
                  [group.key]: !(previous[group.key] ?? (group.attention > 0 || narrowed)),
                }))
              }
              now={now}
              cost={known.cost}
              storage={known.storage}
              onOpen={setOpenId}
            />
          ))}
        </div>
      )}
      {hasMoney && (
        <details className="sources-money">
          <summary>
            Расход и объём данных
            {headline && <small>{headline}</small>}
          </summary>
          <div className="sources-money__body">
            {money.length > 0 && (
              <div className="summary-grid sources-kpis sources-kpis--money">
                {money.map(item => (
                  <KpiCard
                    key={item.key ?? item.label}
                    label={item.label}
                    value={typeof item.value === 'number' ? formatNumber(item.value) : item.value}
                    tone={item.tone ? toneOf(item.tone) : undefined}
                  />
                ))}
              </div>
            )}
            {volume && <SourcesVolume volume={volume} headingId={ids + '-volume'} />}
            {outside && (
              <SourcesOutside outside={outside} totalCostUsd={totalCostUsd} headingId={ids + '-outside'} />
            )}
          </div>
        </details>
      )}
      <SourceDetails
        row={selected ?? shown.current}
        open={Boolean(selected)}
        now={now}
        onClose={() => setOpenId(null)}
      />
    </div>
  );
}
