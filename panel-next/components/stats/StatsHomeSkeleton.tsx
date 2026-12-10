import Link from 'next/link';
import { homeCards, sourcesPageHref, type HomeCardDefinition } from '@/lib/stats-home';
import { sourceTabHref } from '@/lib/navigation';
import { Skeleton } from '../varylo-ui/basic/Skeleton';

/**
 * Placeholders of the Overview blocks. Each one repeats the markup of the finished block (the same grid, rows and
 * paddings) and prints the words that are already known (a mode name, a section heading), so the block that
 * arrives later takes the place without moving the page.
 */

/** Words and links of «Сбор данных» that do not depend on the data; shared with the finished block. */
export function SourcesHead() {
  return (
    <header className="stats-home__panel-head">
      <div>
        <h2 id="stats-home-sources">Сбор данных</h2>
        <p className="stats-home__lead">Откуда берём данные и всё ли обновляется.</p>
      </div>
      <nav className="stats-home__links-row" aria-label="Сбор данных">
        <Link href={sourcesPageHref} className="stats-home__more">
          Все источники <span aria-hidden="true">→</span>
        </Link>
        <Link href={sourceTabHref('runs')} className="stats-home__more">
          Запуски <span aria-hidden="true">→</span>
        </Link>
      </nav>
    </header>
  );
}

const rows = [1, 2, 3] as const;

export function ModeCardSkeleton({
  definition,
}: {
  definition: Pick<HomeCardDefinition, 'key' | 'title' | 'open'>;
}) {
  return (
    <div
      className="stats-home__skeleton-card"
      data-skeleton={definition.key}
      role="status"
      aria-busy="true"
      aria-label={definition.title + ': загрузка'}
    >
      <header className="stats-home__head">
        <h3>{definition.title}</h3>
        <Skeleton className="stats-home__skeleton-slice" height={20} />
        <Skeleton width={140} height={16} />
      </header>
      <ol className="stats-home__top" aria-hidden="true">
        <li className="stats-home__cols">
          <span>&nbsp;</span>
        </li>
        {rows.map(rank => (
          <li key={rank} className="stats-home__row">
            <span className="stats-home__rank">{rank}</span>
            <span className="stats-home__name">
              <Skeleton width="62%" height={18} />
            </span>
            <Skeleton height={16} />
            <Skeleton height={16} />
          </li>
        ))}
      </ol>
      <footer className="stats-home__foot">
        <span className="stats-home__open">
          {definition.open} <span aria-hidden="true">→</span>
        </span>
      </footer>
    </div>
  );
}

export function SourcesSkeleton() {
  return (
    <section
      className="stats-home__panel stats-home__panel--pending"
      aria-labelledby="stats-home-sources"
      data-skeleton="sources"
      aria-busy="true"
    >
      <SourcesHead />
      <p className="sr-only" role="status">
        Загружаем источники…
      </p>
      <div className="stats-home__kpis" aria-hidden="true">
        {[1, 2, 3, 4].map(n => (
          <div key={n} className="stats-home__kpi stats-home__skeleton-kpi">
            <Skeleton width="55%" height={14} />
            <Skeleton width="70%" height={28} />
          </div>
        ))}
      </div>
      <h3 className="stats-home__sub">Требуют внимания</h3>
      <div className="stats-home__skeleton-issues" aria-hidden="true">
        {[1, 2, 3, 4, 5].map(n => (
          <div key={n} className="stats-home__issue stats-home__skeleton-issue">
            <span className="stats-home__issue-name">
              <Skeleton width="48%" height={18} />
              <Skeleton width="32%" height={14} />
            </span>
          </div>
        ))}
      </div>
      <Skeleton className="stats-home__skeleton-more" width={220} height={20} aria-hidden="true" />
    </section>
  );
}

/** The whole Overview as one placeholder: the route-level loading screen for `/` (headings are real, the blocks are bars). */
export function StatsHomeSkeleton() {
  return (
    <section className="stats-home" role="status" aria-busy="true" aria-label="Загрузка данных">
      <header className="page-head">
        <div>
          <h1>Обзор</h1>
          <p>Что с данными: как идёт статистика по режимам, как работает сбор и где искать карты.</p>
        </div>
        <Skeleton width={112} height={40} radius={8} aria-hidden="true" />
      </header>
      <section className="stats-home__section" aria-labelledby="stats-home-modes">
        <h2 id="stats-home-modes">Статистика по режимам</h2>
        <p className="stats-home__lead">
          Срез, дата данных и три лидера. Нажмите на карточку, чтобы открыть режим.
        </p>
        <div className="stats-home__grid">
          {homeCards.map(definition => (
            <ModeCardSkeleton key={definition.key} definition={definition} />
          ))}
        </div>
      </section>
      <div className="stats-home__panels">
        <SourcesSkeleton />
      </div>
    </section>
  );
}
