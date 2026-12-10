import { serverResult } from '@/lib/backend';
import { analyticsRequest } from '@/lib/analytics-query';
import type { AnalyticsData, AnalyticsModule } from '@/lib/types';
import { Analytics } from './Analytics';

/**
 * One analytics module with its data (a server component): a missing required filter is answered by the
 * page itself, a failing module is shown inside its page, so the menu stays and «Обновить» asks again.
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
  let notice: { tone: 'hint' | 'error'; text: string } | null = null;
  if (!missing.length) {
    const result = await serverResult<AnalyticsData>('analytics', backend);
    if (result.data) data = result.data;
    else notice = { tone: 'error', text: result.message };
  }
  const address = clientQuery(page).toString();
  return (
    <>
      {notice && (
        <p
          role={notice.tone === 'error' ? 'alert' : 'status'}
          className={notice.tone === 'error' ? 'notice bad' : 'notice'}
        >
          {notice.text}
        </p>
      )}
      <Analytics
        key={address}
        data={data}
        modules={modules}
        module={moduleKey}
        query={address}
        embedded={embedded}
      />
    </>
  );
}
