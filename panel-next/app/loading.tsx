'use client';
import { useSearchParams } from 'next/navigation';
import { catalogView } from '@/lib/catalog-state';
import { isStatsHome } from '@/lib/stats-sections';
import { panelAction } from '@/lib/navigation';
import { StatsHomeSkeleton } from '@/components/stats/StatsHomeSkeleton';
import { Skeleton } from '@/components/varylo-ui/basic/Skeleton';
export default function Loading() {
  const params = useSearchParams();
  // The Overview (`/` and `/?action=analytics` without a module) has its own blocks, each with its own placeholder.
  const route = panelAction(params);
  if (route === 'home' || (route === 'analytics' && isStatsHome(params.get('stats'))))
    return <StatsHomeSkeleton />;
  const action = params.get('action') || 'list';
  const view = catalogView(params.get('view'));
  const catalog = action === 'list';
  const count = catalog ? (view === 'tiles' ? 15 : Math.min(Number(params.get('per_page')) || 8, 150)) : 4;
  return (
    <section className="page-loading" role="status" aria-label="Загрузка данных" aria-busy="true">
      <Skeleton className="loading-heading" />
      <Skeleton className="loading-caption" />
      {catalog && <Skeleton className="loading-filters" />}
      <div className={catalog && view === 'tiles' ? 'deck-grid-viewport' : undefined}>
        <div
          className={
            catalog
              ? view === 'tiles'
                ? 'loading-tiles'
                : view === 'list'
                  ? 'loading-table'
                  : 'skeleton-grid'
              : 'loading-section'
          }
          aria-hidden="true"
        >
          {Array.from({ length: count }, (_, i) => (
            // biome-ignore lint/suspicious/noArrayIndexKey: static placeholders never reorder
            <Skeleton className="skeleton" key={i} />
          ))}
        </div>
      </div>
      <span className="sr-only">Загрузка данных…</span>
    </section>
  );
}
