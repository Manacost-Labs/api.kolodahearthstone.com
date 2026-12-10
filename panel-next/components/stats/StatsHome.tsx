import { Suspense } from 'react';
import Link from 'next/link';
import { serverResult } from '@/lib/backend';
import { analyticsRequest } from '@/lib/analytics-query';
import {
  buildCard,
  buildSources,
  cardSlice,
  catalogLinks,
  homeCards,
  sourceNorm,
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
import { HomeCardSearch } from './HomeCardSearch';
import { StatsHomeRefresh } from './StatsHomeRefresh';
import { ModeCardSkeleton, SourcesHead, SourcesSkeleton } from './StatsHomeSkeleton';
import './stats-home.css';

const failure = 'Не удалось загрузить статистику.';
/** The registry of modules: a ready object or the request the page has already started (the Overview does not wait for it). */
type Modules = Record<string, AnalyticsModule>;
type Registry = Promise<Modules>;
/** How long a mode card waits for «Сбор данных» (its freshness norm) after its own data is ready. */
export const normGrace = 500;

/** Next's redirect/notFound signals are exceptions too; swallowing the login redirect would hide the login. */
function signal(error: unknown): boolean {
  const digest = (error as { digest?: unknown } | null)?.digest;
  return typeof digest === 'string' && digest.startsWith('NEXT_');
}

/** One module on its own: a failure (even a thrown one) stays on its card; a login redirect still goes through. */
async function load(
  definition: Pick<HomeCardDefinition, 'module' | 'params'>,
  registry: Registry,
): Promise<HomeResult> {
  try {
    const modules = await registry;
    const module = modules[definition.module];
    if (!module) return { data: null, message: 'Раздел недоступен в этой версии API.' };
    const { backend } = analyticsRequest(new URLSearchParams(definition.params), definition.module, module);
    const result = await serverResult<AnalyticsData>('analytics', backend);
    return { data: result.data, message: result.message || failure };
  } catch (error) {
    if (signal(error)) throw error;
    return { data: null, message: failure };
  }
}

/** `null` when the registry did not answer: the card still shows its failure. */
const modulesOf = (registry: Registry): Promise<Modules | null> => registry.catch(() => null);

/** The norm of a tile comes from «Сбор данных», but a slow source list must not hold the four tiles. */
async function normSource(sources: Promise<HomeResult>): Promise<HomeResult | null> {
  let timer: ReturnType<typeof setTimeout> | undefined;
  const grace = new Promise<null>(resolve => {
    timer = setTimeout(() => resolve(null), normGrace);
  });
  try {
    return await Promise.race([sources, grace]);
  } finally {
    clearTimeout(timer);
  }
}

/**
 * The Overview renders block by block (React Suspense): the heading, the catalogue and the placeholders go out at
 * once, every mode card and «Сбор данных» arrive when their own module answers, and a slow module holds nobody.
 * `modules` is the registry or the request for it.
 */
export function StatsHome({ modules }: { modules: Modules | Registry }) {
  const registry: Registry = Promise.resolve(modules);
  registry.catch(() => {}); // each block reports it on its own; this only keeps it from being "unhandled"
  // One request for the sources, shared by the block «Сбор данных» and the norms of the four tiles.
  const sources = load(sourcesDefinition, registry);
  sources.catch(() => {});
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
          Срез, дата данных и три лидера. Нажмите на карточку, чтобы открыть режим.
        </p>
        <div className="stats-home__grid">
          {homeCards.map(definition => (
            <Suspense key={definition.key} fallback={<ModeCardSkeleton definition={definition} />}>
              <ModeCard definition={definition} registry={registry} sources={sources} />
            </Suspense>
          ))}
        </div>
      </section>
      <div className="stats-home__panels">
        <Suspense fallback={<SourcesSkeleton />}>
          <SourcesPanel sources={sources} />
        </Suspense>
        <CatalogBlock />
      </div>
    </section>
  );
}

/** One mode card: its own request; the card is a link into the mode. */
async function ModeCard({
  definition,
  registry,
  sources,
}: {
  definition: HomeCardDefinition;
  registry: Registry;
  sources: Promise<HomeResult>;
}) {
  const result = await load(definition, registry);
  const [modules, norm] = await Promise.all([modulesOf(registry), normSource(sources)]);
  // The norm of a tile's data is the one of its source (`meta.source_id` → a row of the module `sources`).
  const card = buildCard(definition, result, Date.now(), {
    slice: cardSlice(definition, modules?.[definition.module]),
    staleAfterHours: sourceNorm(result.data, norm?.data?.rows),
  });
  return <Card card={card} />;
}

async function SourcesPanel({ sources }: { sources: Promise<HomeResult> }) {
  return <Sources block={buildSources(await sources, Date.now())} />;
}

function Sources({ block }: { block: SourcesBlock }) {
  const more = block.attentionMore;
  return (
    <section
      className="stats-home__panel"
      aria-labelledby="stats-home-sources"
      data-block="sources"
      data-status={block.status}
    >
      <SourcesHead />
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
                <dd className={kpi.known ? undefined : 'stats-home__kpi-empty'}>{kpi.value}</dd>
                {kpi.note ? (
                  <dd className="stats-home__kpi-note">
                    {kpi.note}
                    {kpi.href ? (
                      <>
                        {' · '}
                        <Link href={kpi.href}>{kpi.linkLabel}</Link>
                      </>
                    ) : null}
                  </dd>
                ) : null}
              </div>
            ))}
          </dl>
          <h3 className="stats-home__sub">Требуют внимания</h3>
          {block.attention.length ? (
            <>
              <ul className="stats-home__issues">
                {block.attention.map(item => (
                  <li key={item.kind + (item.id || item.title)}>
                    <Link
                      href={item.href}
                      className="stats-home__issue"
                      data-source={item.kind === 'source' ? item.id : undefined}
                      data-group={item.kind === 'group' ? item.id : undefined}
                    >
                      <span className="stats-home__issue-name">
                        <b title={item.title}>{item.title}</b>
                        {item.site ? <small>{item.site}</small> : null}
                        {item.reason ? (
                          <small className="stats-home__reason" data-tone={item.tone}>
                            {item.reason}
                          </small>
                        ) : null}
                      </span>
                      {item.statusLabel ? (
                        <span className="stats-home__status" data-tone={item.tone}>
                          {item.statusLabel}
                        </span>
                      ) : null}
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
      <HomeCardSearch />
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
        {card.slice ? <span className="stats-home__slice">{card.slice}</span> : null}
        {card.asOf ? (
          <span className="stats-home__asof">
            Данные: <Time value={card.asOf} />
          </span>
        ) : (
          <span className="stats-home__asof">Дата данных не указана</span>
        )}
        {card.freshness?.stale ? (
          <span className="stats-home__fresh" data-tone={card.freshness.tone}>
            {card.freshness.label}
          </span>
        ) : null}
      </header>
      {card.status === 'error' ? (
        <p className="stats-home__state stats-home__state--bad" role="status">
          Не удалось загрузить: {card.message}
        </p>
      ) : card.status === 'empty' ? (
        <p className="stats-home__state">Нет данных за выбранный период</p>
      ) : (
        <ol className="stats-home__top">
          <li className="stats-home__cols" aria-hidden="true">
            <span>{card.columns[0]}</span>
            <span>{card.columns[1]}</span>
          </li>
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
        <span className="stats-home__open">
          {card.open} <span aria-hidden="true">→</span>
        </span>
      </footer>
    </Link>
  );
}
