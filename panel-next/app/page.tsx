import { getPage, getSession, serverData } from '@/lib/backend';
import { cookies } from 'next/headers';
import { redirect } from 'next/navigation';
import { matchesCard } from '@/lib/card-detail';
import { backendQuery, catalogView, defaultPageSize } from '@/lib/catalog-state';
import { cardLangCookieName, redirectLang } from '@/lib/card-locale';
import { Catalog } from '@/components/Catalog';
import { AnalyticsModulePage } from '@/components/AnalyticsModulePage';
import { SourcesPage } from '@/components/sources/SourcesPage';
import { Tokens } from '@/components/Tokens';
import { Editor } from '@/components/Editor';
import { Terms } from '@/components/Terms';
import { isStatsHome, resolveModule } from '@/lib/stats-sections';
import { legacySourcesRedirect, panelAction } from '@/lib/navigation';
import { StatsHome } from '@/components/stats/StatsHome';
import type { AnalyticsModule, Row } from '@/lib/types';
export const dynamic = 'force-dynamic';
export default async function Page({
  searchParams,
}: {
  searchParams: Promise<Record<string, string | string[] | undefined>>;
}) {
  const input = await searchParams;
  const query = new URLSearchParams();
  for (const [key, value] of Object.entries(input)) if (typeof value === 'string') query.set(key, value);
  // Old addresses of the source pages live on «Источники данных» now; every other parameter stays.
  const legacy = legacySourcesRedirect(query);
  if (legacy) {
    await getSession();
    redirect((process.env.NEXT_PUBLIC_PANEL_BASE_PATH || '') + legacy);
  }
  const route = panelAction(query);
  // `/` without `action` and without catalogue parameters is the overview; a catalogue link is a list.
  const action = route === 'home' ? 'analytics' : route;
  if (action === 'list') {
    // One redirect for both saved preferences, so a catalogue link opens on the final address at once:
    // the view and the card language (no Russian names drawn before the translation).
    const jar = await cookies();
    let moved = false;
    const savedView = jar.get('hs_catalog_view')?.value;
    if (!query.has('view') && savedView && ['grid', 'list', 'tiles'].includes(savedView)) {
      query.set('view', catalogView(savedView));
      if (savedView === 'tiles') query.set('per_page', '15');
      moved = true;
    }
    // An address with `lang` (even an unknown one, which the page drops itself) is never overridden.
    const savedLang = query.has('lang') ? null : redirectLang(jar.get(cardLangCookieName)?.value);
    if (savedLang) {
      query.set('lang', savedLang);
      moved = true;
    }
    if (moved) {
      await getSession();
      redirect((process.env.NEXT_PUBLIC_PANEL_BASE_PATH || '') + '/?' + query.toString());
    }
  }
  if (action === 'list' && query.get('view') === 'tiles') query.set('per_page', '15');
  if (action === 'list' && !query.has('per_page'))
    query.set('per_page', String(defaultPageSize(catalogView(query.get('view')))));
  if (action === 'sources') return <SourcesPage query={query.toString()} />;
  if (action === 'analytics') {
    const request = serverData<{ modules: Record<string, AnalyticsModule> }>(
      'panel',
      new URLSearchParams({ action: 'analytics_registry' }),
    );
    // Without `stats` the page opens the overview. It does not wait for the registry: the heading and the catalogue
    // go out at once and every block asks the registry (one shared request) inside its own Suspense.
    if (isStatsHome(query.get('stats'))) {
      return <StatsHome modules={request.then(registry => registry.modules)} />;
    }
    const registry = await request;
    // An old link with a key the registry does not know opens «Мета».
    const moduleKey = resolveModule(query.get('stats'), registry.modules);
    return <AnalyticsModulePage modules={registry.modules} moduleKey={moduleKey} query={query} />;
  }
  const allowed = ['list', 'edit', 'new', 'api_tokens', 'wiki_terms'];
  if (!allowed.includes(action)) query.set('action', 'list');
  // ?card= is client state for the inspector; PHP does not need it.
  const cardParam = query.get('card') || '';
  query.delete('card');
  // The catalogue's sort is `rows_sort`/`rows_dir` in the address and `sort`/`dir` for the PHP list.
  const data = await getPage(action === 'list' ? backendQuery(query) : query);
  let focus: Row | null = null;
  if (cardParam && data.action === 'list' && !data.records.some(row => matchesCard(row, cardParam))) {
    // PHP search is a LIKE match, so look the card up and keep only the exact identifier.
    const lookup = await getPage(
      new URLSearchParams({ action: 'list', card_type: data.cardType || '', q: cardParam, per_page: '150' }),
    );
    focus = lookup.records.find(row => matchesCard(row, cardParam)) ?? null;
  }
  return (
    <>
      {data.error && (
        <p role="alert" className="notice bad">
          {data.error}
        </p>
      )}
      {data.message && (
        <p role="status" className="notice">
          {data.message}
        </p>
      )}
      {data.action === 'api_tokens' ? (
        <Tokens data={data} />
      ) : ['edit', 'new'].includes(data.action) ? (
        <Editor data={data} />
      ) : data.action === 'wiki_terms' ? (
        <Terms data={data} />
      ) : (
        <Catalog data={data} query={query.toString()} focus={focus} />
      )}
    </>
  );
}
