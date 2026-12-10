import { getSession, serverData, serverResult } from '@/lib/backend';
import { sourceTab, sourceTabLabel } from '@/lib/navigation';
import { readState, toOutside, toSourceRows, toVolume } from '@/lib/sources-view';
import type { AnalyticsData, AnalyticsModule, Row } from '@/lib/types';
import { AnalyticsModulePage } from '../AnalyticsModulePage';
import { Parsers } from '../Parsers';
import { SourcesList } from './SourcesList';
import { SourcesOutside } from './SourcesOutside';
import { SourcesRefresh } from './SourcesRefresh';
import { SourcesTabs } from './SourcesTabs';
import './sources-page.css';

/**
 * «Источники данных» — `/?action=sources&tab=list|costs|runs`. An async server component: it takes the
 * query string of the address and loads its own data, like `StatsHome`; `app/page.tsx` only calls it.
 * The heading is the name of the tab, the same words as the menu and the breadcrumb.
 */
export async function SourcesPage({ query }: { query: string }) {
  const params = new URLSearchParams(query);
  const tab = sourceTab(params.get('tab'));
  return (
    <section className="sources-page" data-tab={tab}>
      <h1 className="sources-page__title">{sourceTabLabel(tab)}</h1>
      <SourcesTabs tab={tab} />
      {tab === 'list' ? (
        <List params={params} />
      ) : (
        // The two older pages keep their own description and «Обновить»; their heading is the one above.
        <div className="sources-page__embedded">
          {tab === 'runs' ? <Runs params={params} /> : <Module params={params} />}
          {tab === 'costs' && <CostsOutside />}
        </div>
      )}
    </section>
  );
}

async function List({ params }: { params: URLSearchParams }) {
  // All sources, always: the filters work in the browser, so the totals never depend on them.
  const result = await serverResult<AnalyticsData>('analytics', new URLSearchParams({ module: 'sources' }));
  if (!result.data)
    return (
      <div className="sources-list">
        <p role="alert" className="notice bad">
          {result.message}
        </p>
        <SourcesRefresh />
      </div>
    );
  const data = result.data;
  const initial = readState(params);
  // Keyed by the filters of the address, so a link to another filtered view (Ctrl+K) starts from it.
  const key = [initial.q, initial.status, initial.site, initial.source, initial.sort].join('|');
  return (
    <SourcesList
      key={key}
      data={{ ...data, summary: Array.isArray(data.summary) ? data.summary : [] }}
      rows={toSourceRows(data.rows)}
      initial={initial}
      serverNow={Date.now()}
      outside={toOutside(data.outside_registry)}
      volume={toVolume(data.volume)}
      totalCostUsd={totalCost(data.usage_totals)}
    />
  );
}

/** `cost_usd` of the provider totals the module sends as `usage_totals`. */
function totalCost(value: unknown): number | null {
  const cost =
    typeof value === 'object' && value !== null ? (value as Record<string, unknown>).cost_usd : null;
  return typeof cost === 'number' && Number.isFinite(cost) ? cost : null;
}

async function Runs({ params }: { params: URLSearchParams }) {
  const session = await getSession();
  const response = await serverData<{ data: Row }>('parsers', new URLSearchParams());
  // Keyed by the filters so a link to another filtered view (e.g. from Ctrl+K) starts from that address.
  return (
    <Parsers
      key={['q', 'status', 'section'].map(key => params.get(key) || '').join('|')}
      initial={response.data}
      csrf={session.parserCsrf}
    />
  );
}

async function Module({ params }: { params: URLSearchParams }) {
  const registry = await serverData<{ modules: Record<string, AnalyticsModule> }>(
    'panel',
    new URLSearchParams({ action: 'analytics_registry' }),
  );
  // The old module `providers`; the backend is asked with its own filters only.
  if (!registry.modules.providers)
    return (
      <p role="alert" className="notice bad">
        Раздел недоступен в этой версии API.
      </p>
    );
  const forBackend = new URLSearchParams(params);
  forBackend.delete('tab');
  return (
    <AnalyticsModulePage
      modules={registry.modules}
      moduleKey="providers"
      embedded
      query={forBackend}
      clientQuery={page => {
        const next = new URLSearchParams(page);
        next.set('action', 'sources');
        next.set('tab', 'costs');
        return next;
      }}
    />
  );
}

/** On «Расходы»: who spends outside the registry. The list uses the same module, so the numbers are the same. */
async function CostsOutside() {
  const result = await serverResult<AnalyticsData>('analytics', new URLSearchParams({ module: 'sources' }));
  const outside = result.data ? toOutside(result.data.outside_registry) : null;
  if (!outside)
    return (
      // Not a banner: when usage is off, the one banner above already says why.
      <p className="muted-note">Расход сборщиков вне реестра: нет данных.</p>
    );
  return (
    <div className="sources-costs-outside">
      <SourcesOutside
        outside={outside}
        totalCostUsd={result.data ? totalCost(result.data.usage_totals) : null}
        headingId="sources-costs-outside"
      />
    </div>
  );
}
