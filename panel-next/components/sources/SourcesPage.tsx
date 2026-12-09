import { getSession, serverData } from '@/lib/backend';
import { sourceTab } from '@/lib/navigation';
import type { AnalyticsModule, Row } from '@/lib/types';
import { AnalyticsModulePage } from '../AnalyticsModulePage';
import { Parsers } from '../Parsers';
import { SourcesTabs } from './SourcesTabs';

/**
 * «Источники данных» — `/?action=sources&tab=list|costs|runs`. An async server component: it takes the
 * query string of the address and loads its own data, like `StatsHome`; `app/page.tsx` only calls it.
 * Contract for E25 S10 (#197): the content of this folder is redone there, the page and the menu stay.
 */
export async function SourcesPage({ query }: { query: string }) {
  const params = new URLSearchParams(query);
  const tab = sourceTab(params.get('tab'));
  return (
    <section className="sources-page">
      <SourcesTabs tab={tab} />
      {tab === 'runs' ? <Runs params={params} /> : <Module tab={tab} params={params} />}
    </section>
  );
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

async function Module({ tab, params }: { tab: 'list' | 'costs'; params: URLSearchParams }) {
  const registry = await serverData<{ modules: Record<string, AnalyticsModule> }>(
    'panel',
    new URLSearchParams({ action: 'analytics_registry' }),
  );
  // The old modules `overview` (list) and `providers` (costs); the backend is asked with their own filters only.
  const moduleKey = tab === 'costs' ? 'providers' : 'overview';
  if (!registry.modules[moduleKey])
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
      moduleKey={moduleKey}
      query={forBackend}
      clientQuery={page => {
        const next = new URLSearchParams(page);
        next.set('action', 'sources');
        if (tab === 'costs') next.set('tab', 'costs');
        return next;
      }}
    />
  );
}
