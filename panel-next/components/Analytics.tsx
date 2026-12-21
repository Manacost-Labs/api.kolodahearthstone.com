'use client';
import { useEffect, useMemo, useRef, useState, useTransition } from 'react';
import { useRouter } from 'next/navigation';
import { withoutRenders } from '@/lib/card-artwork';
import { extraLabel, formatNumber, toneOf } from '@/lib/format';
import { maxPage, pageNumber, statsPageSize } from '@/lib/analytics-query';
import type { Freshness } from '@/lib/freshness';
import {
  countShownElsewhere,
  isChanged,
  isPartial,
  isServerPaged,
  loadFailureReason,
  pageCaption,
  statsKpis,
  visibleParams,
} from '@/lib/stats-view';
import { statsHref } from '@/lib/stats-sections';
import { queryHref, text } from '@/lib/model';
import type { AnalyticsData, AnalyticsModule, Row } from '@/lib/types';
import { DataTable } from './DataTable';
import { RecordDetails } from './Details';
import { ProviderUsage } from './ProviderUsage';
import { Reliability } from './Reliability';
import { EmptyState, KpiCard, StatusBadge, Time, Value } from './ui';
import { ArrowClockwiseIcon } from '@phosphor-icons/react/dist/ssr/ArrowClockwise';
import { StatsModuleTabs } from './StatsModuleTabs';
import { Button } from './varylo-ui/basic/Button';
import { ModuleView } from './stats/ModuleView';
import { StatsFilters } from './stats/StatsFilters';
import { StatsPager } from './stats/StatsPager';
import './stats/stats-error.css';
export function Analytics({
  data: source,
  modules,
  module,
  query,
  embedded = false,
  failure = null,
  freshness = null,
}: {
  data: AnalyticsData;
  modules: Record<string, AnalyticsModule>;
  module: string;
  query: string;
  /** Inside a page that already has its h1 (the tabs of «Источники данных»): no second heading. */
  embedded?: boolean;
  /** The module did not load: the data block shows the reason and «Повторить» instead of an empty set. */
  failure?: { status: number; message: string } | null;
  /** The note shared with the Overview tile; the warning shows only when `stale`. */
  freshness?: Freshness | null;
}) {
  // Tables, tiles and record details of the statistics draw arts and portraits, not finished cards.
  const data = useMemo(() => withoutRenders(source), [source]);
  const router = useRouter();
  const [pending, start] = useTransition();
  const [selected, setSelected] = useState<Row | null>(null);
  // «Повторить»: a success moves focus to the data block; a repeated failure remounts the alert (key) so it is read again.
  const retried = useRef(false);
  const dataBlock = useRef<HTMLDivElement>(null);
  const [attempt, setAttempt] = useState(0);
  useEffect(() => {
    if (!retried.current) return;
    if (failure) setAttempt(count => count + 1);
    else {
      retried.current = false;
      dataBlock.current?.focus();
    }
  }, [failure]);
  const retry = () => {
    retried.current = true;
    start(() => router.refresh());
  };
  const params = new URLSearchParams(query);
  const definition = modules[module];
  // A sort or table search the reader typed lives only in the address (useUrlState): keep it when a filter or the page changes.
  const go = (changes: Record<string, string | number | null>) => {
    const live = new URLSearchParams(window.location.search);
    const kept: Record<string, string> = {};
    for (const key of ['rows_sort', 'rows_dir', 'rows_q'])
      if (live.has(key) && !(key in changes)) kept[key] = live.get(key) ?? '';
    start(() => router.push(queryHref(query, { ...kept, ...changes })));
  };
  // A required filter without a value: the module has nothing to show yet, only the field.
  const missing = visibleParams(definition).some(
    ([key, param]) => param.required && !(params.get(key) || '').trim(),
  );
  const kpis = statsKpis(module, data, definition);
  const pageNo = pageNumber(params.get('page'), maxPage(definition));
  const total = Number(data.meta?.total) || data.rows?.length || 0;
  // The last page the data (and the backend's `offset` limit) reaches; a page past it has no rows.
  const lastPage = Math.max(1, Math.min(Math.ceil(total / statsPageSize), maxPage(definition)));
  const paged = isServerPaged(module, definition);
  const beyond = paged && pageNo > 1 && total > 0 && !data.rows?.length;
  const extras = Object.entries(data).filter(
    ([key]) =>
      ![
        'ok',
        'module',
        'title',
        'description',
        'summary',
        'columns',
        'rows',
        'meta',
        'provider_usage',
        // The filters already use them (lists and the hints beside the period).
        'options',
        'option_hints',
      ].includes(key),
  );
  return (
    <section aria-busy={pending}>
      <header className="page-head">
        <div>
          {!embedded && <h1>{data.title}</h1>}
          <p>{data.description}</p>
        </div>
        <button className="button secondary" type="button" onClick={() => start(() => router.refresh())}>
          <ArrowClockwiseIcon size={16} aria-hidden="true" /> Обновить
        </button>
      </header>
      <div className="analytics-layout">
        <StatsModuleTabs modules={modules} module={module} />
        <div className="analytics-main" data-module={module}>
          <StatsFilters
            definition={definition}
            data={data}
            query={params}
            changed={isChanged(definition, params)}
            onChange={go}
            onReset={() => start(() => router.push(statsHref(module)))}
          />
          {missing ? (
            <EmptyState title="Выберите карту">
              Введите название карты в поле выше и нажмите Enter — покажем её винрейт, колоды и динамику.
            </EmptyState>
          ) : failure ? (
            <div className="stats-body stats-error" data-busy={pending}>
              <p key={attempt} role="alert" className="stats-error__text">
                {`Не удалось загрузить: ${loadFailureReason(failure.status, failure.message)}`}
              </p>
              <Button variant="secondary" onClick={retry}>
                <ArrowClockwiseIcon size={16} aria-hidden="true" /> Повторить
              </Button>
            </div>
          ) : (
            <div
              className="stats-body"
              data-busy={pending}
              ref={dataBlock}
              role="region"
              aria-label="Данные статистики"
              tabIndex={-1}
            >
              <div className="summary-grid stats-kpis">
                {kpis.map(item => (
                  <KpiCard
                    key={item.key}
                    label={item.label}
                    value={item.at ? <Time value={item.at} /> : item.value}
                    hint={item.hint}
                    tone={toneOf(item.tone)}
                  />
                ))}
              </div>
              <div className="data-status">
                {freshness?.stale && <StatusBadge tone="warning" label={freshness.label} />}
                {/* «Данные на» in the KPI row already says when; repeat it only when no KPI does. */}
                {Boolean(data.meta?.updated_at) &&
                  !kpis.some(item => item.key === 'data_as_of') &&
                  (data.provider_usage as { available?: unknown } | undefined)?.available !== false && (
                    <span>
                      Обновлено: <Time value={data.meta?.updated_at} />
                    </span>
                  )}
              </div>
              <ModuleView module={module} data={data} />
              {'provider_usage' in data && <ProviderUsage data={data.provider_usage} />}
              {beyond ? (
                <EmptyState
                  title="Такой страницы нет"
                  action={
                    <Button
                      variant="secondary"
                      onClick={() => go({ page: lastPage === 1 ? null : lastPage })}
                    >
                      Перейти на последнюю страницу
                    </Button>
                  }
                >
                  {`Данные заканчиваются на странице ${formatNumber(lastPage)}: всего ${formatNumber(total)}.`}
                </EmptyState>
              ) : data.rows?.length ? (
                <DataTable
                  key={module}
                  rows={data.rows}
                  columns={data.columns}
                  onDetail={setSelected}
                  hideCount={countShownElsewhere(kpis, paged)}
                  paged={paged}
                />
              ) : 'provider_usage' in data ? null : (
                <EmptyState title="По этим условиям данных нет">
                  Измените фильтры или выберите другой набор.
                </EmptyState>
              )}
              {!paged && data.rows?.length > 0 && isPartial(data) && (
                <p className="stats-note">
                  Показаны первые {formatNumber(data.rows.length)} из {formatNumber(total)}.
                </p>
              )}
              {paged && data.rows?.length > 0 && (
                <StatsPager
                  caption={pageCaption(pageNo, data.rows.length, total)}
                  page={pageNo}
                  pageCount={lastPage}
                  onPage={next => go({ page: next === 1 ? null : next })}
                />
              )}
            </div>
          )}
          {extras.map(([key, value]) =>
            key === 'parsing_reliability' ? (
              <Reliability key={key} data={value} />
            ) : (
              <details key={key} className="extra-data">
                <summary>{extraLabel(key)}</summary>
                <Value value={value} name={key} />
              </details>
            ),
          )}
        </div>
      </div>
      {selected && (
        <RecordDetails
          title={text(
            selected.name_ru || selected.name || selected.label || selected.source_id,
            'Детали записи',
          )}
          row={selected}
          onClose={() => setSelected(null)}
        />
      )}
    </section>
  );
}
