import Link from 'next/link';
import { serverResult } from '@/lib/backend';
import { analyticsRequest } from '@/lib/analytics-query';
import {
  buildCard,
  buildSources,
  catalogLinks,
  homeCards,
  sourcesDefinition,
  type HomeCard,
  type HomeCardDefinition,
  type HomeResult,
  type SourcesBlock,
} from '@/lib/stats-home';
import { catalogHome } from '@/lib/navigation';
import type { AnalyticsData, AnalyticsModule } from '@/lib/types';
import { ClassIcon } from '../ClassIcon';
import { Time } from '../ui';
import { StatsHomeRefresh } from './StatsHomeRefresh';
import './stats-home.css';

const failure = 'Не удалось загрузить статистику.';

/** One module on its own: a failure (even a thrown one) stays on its card; a login redirect still goes through. */
async function load(
  definition: Pick<HomeCardDefinition, 'module' | 'params'>,
  modules: Record<string, AnalyticsModule>,
): Promise<HomeResult> {
  const module = modules[definition.module];
  if (!module) return { data: null, message: 'Раздел недоступен в этой версии API.' };
  const { backend } = analyticsRequest(new URLSearchParams(definition.params), definition.module, module);
  try {
    const result = await serverResult<AnalyticsData>('analytics', backend);
    return { data: result.data, message: result.message || failure };
  } catch (error) {
    // Next's redirect/notFound signals are exceptions too; swallowing the login redirect would hide the login.
    const digest = (error as { digest?: unknown } | null)?.digest;
    if (typeof digest === 'string' && digest.startsWith('NEXT_')) throw error;
    return { data: null, message: failure };
  }
}

export async function StatsHome({ modules }: { modules: Record<string, AnalyticsModule> }) {
  // The four modes and the sources are separate requests: a failure stays in its own card or block.
  const [results, sourcesResult] = await Promise.all([
    Promise.all(homeCards.map(definition => load(definition, modules))),
    load(sourcesDefinition, modules),
  ]);
  const cards = homeCards.map((definition, index) => buildCard(definition, results[index]));
  const sources = buildSources(sourcesResult);
  return (
    <section className="stats-home">
      <header className="page-head">
        <div>
          <h1>Обзор</h1>
          <p>Что с данными: как идёт статистика по режимам, как работает сбор и где искать карты.</p>
        </div>
        <StatsHomeRefresh />
      </header>
      <section className="stats-home__section" aria-labelledby="stats-home-modes">
        <h2 id="stats-home-modes">Статистика по режимам</h2>
        <p className="stats-home__lead">
          Дата данных и три лидера. Нажмите на карточку, чтобы открыть режим.
        </p>
        <div className="stats-home__grid">
          {cards.map(card => (
            <Card key={card.key} card={card} />
          ))}
        </div>
      </section>
      <div className="stats-home__panels">
        <Sources block={sources} />
        <CatalogBlock />
      </div>
    </section>
  );
}

function Sources({ block }: { block: SourcesBlock }) {
  const more = block.attentionTotal - block.attention.length;
  return (
    <section
      className="stats-home__panel"
      aria-labelledby="stats-home-sources"
      data-block="sources"
      data-status={block.status}
    >
      <header className="stats-home__panel-head">
        <div>
          <h2 id="stats-home-sources">Сбор данных</h2>
          <p className="stats-home__lead">Откуда берём данные и всё ли обновляется.</p>
        </div>
        <Link href={block.href} className="stats-home__more">
          Источники данных <span aria-hidden="true">→</span>
        </Link>
      </header>
      {block.status === 'error' ? (
        <p className="stats-home__state stats-home__state--bad" role="status">
          Не удалось загрузить: {block.message}
        </p>
      ) : (
        <>
          <dl className="stats-home__kpis">
            {block.kpis.map(kpi => (
              <div key={kpi.key} className="stats-home__kpi" data-kpi={kpi.key} data-tone={kpi.tone}>
                <dt>{kpi.label}</dt>
                <dd>{kpi.value}</dd>
              </div>
            ))}
          </dl>
          <h3 className="stats-home__sub">Требуют внимания</h3>
          {block.attention.length ? (
            <>
              <ul className="stats-home__issues">
                {block.attention.map(item => (
                  <li key={item.id || item.title}>
                    <Link href={item.href} className="stats-home__issue" data-source={item.id}>
                      <span className="stats-home__issue-name">
                        <b title={item.title}>{item.title}</b>
                        {item.site ? <small>{item.site}</small> : null}
                      </span>
                      <span className="stats-home__status" data-tone={item.tone}>
                        {item.statusLabel}
                      </span>
                    </Link>
                  </li>
                ))}
              </ul>
              {more > 0 ? (
                <Link href={block.attentionHref} className="stats-home__more">
                  И ещё {more} в списке источников <span aria-hidden="true">→</span>
                </Link>
              ) : null}
            </>
          ) : (
            <p className="stats-home__state stats-home__state--calm">
              Источников, которые требуют внимания, нет.
            </p>
          )}
        </>
      )}
    </section>
  );
}

function CatalogBlock() {
  const links = catalogLinks();
  const base = process.env.NEXT_PUBLIC_PANEL_BASE_PATH || '';
  return (
    <section className="stats-home__panel" aria-labelledby="stats-home-catalog" data-block="catalog">
      <header className="stats-home__panel-head">
        <div>
          <h2 id="stats-home-catalog">Каталог карт</h2>
          <p className="stats-home__lead">Все карты и их данные: найти, открыть, поправить.</p>
        </div>
        <Link href={catalogHome} className="stats-home__more">
          Открыть каталог <span aria-hidden="true">→</span>
        </Link>
      </header>
      <form className="stats-home__search" action={base + '/'} method="get" role="search">
        <input type="hidden" name="action" value="list" />
        <label>
          <span>Найти карту</span>
          <input type="search" name="q" placeholder="Название, ID или текст" autoComplete="off" required />
        </label>
        <label>
          <span>Раздел</span>
          <select name="card_type" defaultValue="">
            {links.map(link => (
              <option key={link.key} value={link.key}>
                {link.label}
              </option>
            ))}
          </select>
        </label>
        <button type="submit" className="button">
          Найти
        </button>
      </form>
      <h3 className="stats-home__sub">Разделы</h3>
      <ul className="stats-home__links">
        {links.map(link => (
          <li key={link.key}>
            <Link href={link.href} prefetch={false}>
              {link.label}
            </Link>
          </li>
        ))}
      </ul>
    </section>
  );
}

function Card({ card }: { card: HomeCard }) {
  return (
    <Link href={card.href} className="stats-home__card" data-card={card.key} data-status={card.status}>
      <header className="stats-home__head">
        <h3>{card.title}</h3>
        {card.asOf ? (
          <span className="stats-home__asof" data-stale={card.stale || undefined}>
            Данные на <Time value={card.asOf} />
            {card.stale ? ' · устарело' : ''}
          </span>
        ) : (
          <span className="stats-home__asof">Дата данных не указана</span>
        )}
      </header>
      {card.status === 'error' ? (
        <p className="stats-home__state stats-home__state--bad" role="status">
          Не удалось загрузить: {card.message}
        </p>
      ) : card.status === 'empty' ? (
        <p className="stats-home__state">Нет данных за выбранный период</p>
      ) : (
        <ol className="stats-home__top">
          {card.rows.map(row => (
            <li key={row.rank} className="stats-home__row" data-icon={row.icon || undefined}>
              <span className="stats-home__rank">{row.rank}</span>
              {row.icon ? <ClassIcon slug={row.classSlug} size={32} className="stats-home__icon" /> : null}
              <span className="stats-home__name">
                <b title={row.title}>{row.title}</b>
                {row.subtitle ? <small lang="en">{row.subtitle}</small> : null}
              </span>
              <span className="stats-home__num stats-home__num--first">{row.first}</span>
              <span className="stats-home__num" data-up={row.up || undefined}>
                {row.second}
              </span>
            </li>
          ))}
        </ol>
      )}
      <footer className="stats-home__foot">
        <span>{card.legend}</span>
        <span className="stats-home__open">
          {card.open} <span aria-hidden="true">→</span>
        </span>
      </footer>
    </Link>
  );
}
