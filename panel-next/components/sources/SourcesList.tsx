'use client';
import { useCallback, useEffect, useId, useMemo, useRef, useState, type ReactNode } from 'react';
import { MagnifyingGlassIcon } from '@phosphor-icons/react/dist/ssr/MagnifyingGlass';
import { countLabel, formatNumber, formatRelative, formatSchedule, toneOf } from '@/lib/format';
import { formatBytes, formatUsd } from '@/lib/provider-usage';
import {
  defaultState,
  filterRows,
  groupBySite,
  isFiltered,
  siteOptions,
  sortKeys,
  sortLabels,
  sortRows,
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
import { SourceDetails, SourceStatus } from './SourceDetails';
import { SourcesOutside } from './SourcesOutside';
import { SourcesRefresh } from './SourcesRefresh';
import { SourcesVolume } from './SourcesVolume';

// A KPI that is also a filter: it applies the status of the same name (the counts match the list by construction).
const kpiFilters: Record<string, string> = { working: 'ok', attention: 'attention', disabled: 'disabled' };
const sourceForms = { one: 'источник', few: 'источника', many: 'источников' };
const requestForms = { one: 'запрос', few: 'запроса', many: 'запросов' };
const all = 'all';

const when = (value: string | null, now: number) => (value ? formatRelative(value, now) : 'ещё не было');

function Cell({ label, className, children }: { label: string; className?: string; children: ReactNode }) {
  return (
    <div className={'sources-cell ' + (className ?? '')}>
      <span className="sources-cell__label">{label}</span>
      {children}
    </div>
  );
}

function Row({ row, now, onOpen }: { row: SourceRow; now: number; onOpen: () => void }) {
  const next = formatSchedule(row.nextRunAt, now);
  return (
    <li className="sources-row">
      <Cell label="Источник" className="sources-cell--title">
        <button type="button" className="sources-row__open" aria-haspopup="dialog" onClick={onOpen}>
          {row.title}
        </button>
        <span className="sources-row__what">{row.description}</span>
        <span className="sources-row__group">Раздел: {row.group}</span>
      </Cell>
      <Cell label="Как часто" className="sources-cell--when">
        {row.schedule || '—'}
      </Cell>
      <Cell label="Обновления" className="sources-cell--times">
        <span>
          Последний успех:{' '}
          <time dateTime={row.lastSuccessAt ?? undefined}>{when(row.lastSuccessAt, now)}</time>
        </span>
        <span data-overdue={next.overdue || undefined}>
          Следующий запуск: {row.nextRunAt ? next.label : '—'}
        </span>
      </Cell>
      <Cell label="Статус" className="sources-cell--status">
        <SourceStatus row={row} />
      </Cell>
      <Cell label="Расход за 30 дней" className="sources-cell--cost">
        <strong>{formatUsd(row.costUsd)}</strong>
        <span>
          {row.requests === null ? '—' : countLabel(row.requests, requestForms)} ·{' '}
          {formatBytes(row.trafficBytes)}
        </span>
        {row.failed !== null && row.failed > 0 && (
          <span className="sources-cell__warn">неудачных: {formatNumber(row.failed)}</span>
        )}
      </Cell>
      <Cell label="Объём данных" className="sources-cell--storage">
        {formatBytes(row.storageBytes)}
      </Cell>
    </li>
  );
}

/** The list «Все источники»: totals, filters kept in the address, groups by site, one drawer for the details. */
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
  const [openId, setOpenId] = useState<string | null>(
    // `source=<id>` opens the details of that source at once.
    initial.source && rows.some(row => row.sourceId === initial.source) ? initial.source : null,
  );
  const shown = useRef<SourceRow | null>(null);
  // The first render uses the server's clock (same text on both sides); the browser's clock takes over after.
  const [now, setNow] = useState(serverNow);
  useEffect(() => setNow(Date.now()), []);

  const change = useCallback((changes: Partial<SourcesState>) => {
    setState(previous => {
      const next = { ...previous, ...changes };
      const url = writeState(new URLSearchParams(window.location.search), next);
      window.history.replaceState(null, '', window.location.pathname + (url.size ? `?${url}` : ''));
      return next;
    });
  }, []);

  const visible = useMemo(() => sortRows(filterRows(rows, state), state.sort), [rows, state]);
  const groups = useMemo(() => groupBySite(visible), [visible]);
  const sites = useMemo(() => siteOptions(rows), [rows]);
  const statuses = useMemo(() => statusOptions(rows), [rows]);
  const siteValue =
    sites.find(site => [site.value, site.label].some(item => item.toLowerCase() === state.site.toLowerCase()))
      ?.value ?? (state.site ? '' : all);
  const selected = openId ? (rows.find(row => row.sourceId === openId) ?? null) : null;
  if (selected) shown.current = selected;
  const changed = isFiltered(state) || state.sort !== defaultState.sort;
  const warnings = Array.isArray(data.warnings) ? data.warnings.filter(item => typeof item === 'string') : [];

  return (
    <div className="sources-list">
      <div className="page-head">
        <div>
          <p>{data.description}</p>
        </div>
        <SourcesRefresh />
      </div>
      {warnings.map(text => (
        <p key={text} role="status" className="notice">
          {text}
        </p>
      ))}
      <section aria-labelledby={ids + '-totals'} className="sources-totals">
        <h2 id={ids + '-totals'} className="sources-section-title">
          Итоги
          <small>по всем {countLabel(rows.length, sourceForms)}, фильтры ниже на них не влияют</small>
        </h2>
        <div className="summary-grid sources-kpis">
          {data.summary.map(item => {
            const filter = item.key ? kpiFilters[item.key] : undefined;
            return (
              <KpiCard
                key={item.key ?? item.label}
                label={item.label}
                value={typeof item.value === 'number' ? formatNumber(item.value) : item.value}
                tone={item.tone ? toneOf(item.tone) : undefined}
                pressed={filter ? state.status === filter : undefined}
                onSelect={
                  filter ? () => change({ status: state.status === filter ? '' : filter }) : undefined
                }
              />
            );
          })}
        </div>
      </section>
      {volume && <SourcesVolume volume={volume} headingId={ids + '-volume'} />}
      <form
        className="sources-filters"
        role="search"
        aria-label="Фильтры источников"
        onSubmit={e => e.preventDefault()}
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
        <div className="sources-field">
          <label id={ids + '-status-label'} htmlFor={ids + '-status'}>
            Статус
          </label>
          <Select
            size="lg"
            id={ids + '-status'}
            aria-labelledby={ids + '-status-label'}
            value={state.status || all}
            onValueChange={value => change({ status: value === all ? '' : value })}
            options={[
              { value: all, label: 'Все статусы' },
              { value: 'attention', label: 'Требуют внимания' },
              ...statuses,
            ]}
          />
        </div>
        <div className="sources-field">
          <label id={ids + '-site-label'} htmlFor={ids + '-site'}>
            Сайт
          </label>
          <Select
            size="lg"
            id={ids + '-site'}
            aria-labelledby={ids + '-site-label'}
            value={siteValue}
            placeholder="Все сайты"
            onValueChange={value => change({ site: value === all ? '' : value })}
            options={[{ value: all, label: 'Все сайты' }, ...sites]}
          />
        </div>
        <div className="sources-field">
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
        <div className="sources-field sources-field--reset" hidden={!changed}>
          <Button type="button" variant="ghost" size="lg" onClick={() => change(defaultState)}>
            Сбросить
          </Button>
        </div>
      </form>
      <p className="sources-found" role="status">
        <strong>
          Показано {formatNumber(visible.length)} из {countLabel(rows.length, sourceForms)}
        </strong>
        {isFiltered(state) && visible.length > 0 && (
          <span>
            {' '}
            · по выбранным: {formatUsd(sumKnown(visible.map(row => row.costUsd)))} за 30 дней,{' '}
            {formatBytes(sumKnown(visible.map(row => row.storageBytes)))} данных
          </span>
        )}
      </p>
      {visible.length === 0 ? (
        <div className="empty sources-empty">
          <strong>Ничего не найдено</strong>
          <p>Измените поиск или сбросьте фильтры.</p>
          <Button type="button" variant="secondary" onClick={() => change(defaultState)}>
            Сбросить
          </Button>
        </div>
      ) : (
        <div className="sources-groups">
          <div className="sources-head" aria-hidden="true">
            <span>Источник</span>
            <span>Как часто</span>
            <span>Обновления</span>
            <span>Статус</span>
            <span>Расход за 30 дней</span>
            <span>Объём</span>
          </div>
          {groups.map((group, index) => (
            <section key={group.key} className="sources-group" aria-labelledby={ids + '-g-' + index}>
              <header className="sources-group__head">
                <h2 id={ids + '-g-' + index}>{group.name}</h2>
                <span>{countLabel(group.rows.length, sourceForms)}</span>
                {group.attention > 0 && (
                  <span data-warn>требуют внимания: {formatNumber(group.attention)}</span>
                )}
                <span className="sources-group__sum">
                  {formatUsd(group.costUsd)} · {formatBytes(group.storageBytes)}
                </span>
              </header>
              <ul className="sources-rows">
                {group.rows.map(row => (
                  <Row key={row.sourceId} row={row} now={now} onOpen={() => setOpenId(row.sourceId)} />
                ))}
              </ul>
            </section>
          ))}
        </div>
      )}
      {outside && !isFiltered(state) && (
        <SourcesOutside outside={outside} totalCostUsd={totalCostUsd} headingId={ids + '-outside'} />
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
