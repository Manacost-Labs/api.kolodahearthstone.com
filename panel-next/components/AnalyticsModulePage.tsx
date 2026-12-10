import { serverResult } from '@/lib/backend';
import { analyticsRequest } from '@/lib/analytics-query';
import { freshnessFlags, freshnessNote, type Freshness } from '@/lib/freshness';
import { dataDate, sourceNorm } from '@/lib/stats-home';
import type { AnalyticsData, AnalyticsModule } from '@/lib/types';
import { Analytics } from './Analytics';

/**
 * One analytics module with its data (a server component): a missing required filter is answered by the
 * page itself, a failing module is shown inside its data block (reason and «Повторить»), so the title, the
 * menu and the filters stay where they are. The freshness note is the one of the Overview tile (`freshnessNote`,
 * the norm is the source's own `stale_after_hours`).
 * `clientQuery` turns the address the page keeps into the one its links build on (default: the same).
 */
export async function AnalyticsModulePage({
  modules,
  moduleKey,
  query,
  clientQuery = page => page,
  embedded = false,
}: {
  modules: Record<string, AnalyticsModule>;
  moduleKey: string;
  query: URLSearchParams;
  clientQuery?: (page: URLSearchParams) => URLSearchParams;
  /** The page around already has its h1. */
  embedded?: boolean;
}) {
  const definition = modules[moduleKey];
  const { backend, page, missing } = analyticsRequest(query, moduleKey, definition);
  let data: AnalyticsData = {
    ok: true,
    title: definition.title,
    description: definition.description,
    columns: [],
    rows: [],
    summary: [],
    meta: {},
  };
  let failure: { status: number; message: string } | null = null;
  let freshness: Freshness | null = null;
  if (!missing.length) {
    // The norm comes from `sources`, which does not depend on this answer: ask in parallel, never wait long for it.
    const sourceRows = sourceRowsOf(modules, moduleKey);
    const [result, rows] = await Promise.all([serverResult<AnalyticsData>('analytics', backend), sourceRows]);
    if (result.data) {
      data = result.data;
      freshness = freshnessNote({
        asOf: dataDate(result.data),
        staleAfterHours: sourceNorm(result.data, rows),
        ...freshnessFlags(result.data.meta),
      });
    } else failure = { status: result.status, message: result.message };
  }
  const address = clientQuery(page).toString();
  return (
    <Analytics
      key={address}
      data={data}
      modules={modules}
      module={moduleKey}
      query={address}
      embedded={embedded}
      failure={failure}
      freshness={freshness}
    />
  );
}

/** The rows of the module `sources` (their `stale_after_hours`); undefined on a failure or a timeout: the norm is then dropped. */
const SOURCES_TIMEOUT_MS = 2500;
async function sourceRowsOf(modules: Record<string, AnalyticsModule>, moduleKey: string) {
  const sources = modules.sources;
  if (!sources || moduleKey === 'sources') return undefined;
  try {
    const { backend } = analyticsRequest(new URLSearchParams(), 'sources', sources);
    const result = await serverResult<AnalyticsData>('analytics', backend, SOURCES_TIMEOUT_MS);
    return result.data?.rows;
  } catch (error) {
    // The login redirect is an exception too; only a failed request is swallowed.
    const digest = (error as { digest?: unknown } | null)?.digest;
    if (typeof digest === 'string' && digest.startsWith('NEXT_')) throw error;
    return undefined;
  }
}
