import { countLabel, formatNumber } from '@/lib/format';
import { formatBytes, formatUsd } from '@/lib/provider-usage';
import { shareLabel, type Outside } from '@/lib/sources-view';

const collectorForms = { one: 'сборщик', few: 'сборщика', many: 'сборщиков' };
const requestForms = { one: 'запрос', few: 'запроса', many: 'запросов' };
const variantForms = { one: 'вариант', few: 'варианта', many: 'вариантов' };

/**
 * «Сборщики вне реестра»: collectors that spend provider budget but are not in the list of sources.
 * A server component without state, so the list and the tab «Расходы» show the very same block.
 * `totalCostUsd` is the provider total of the period: the shares are of it.
 */
export function SourcesOutside({
  outside,
  totalCostUsd,
  headingId,
}: {
  outside: Outside;
  totalCostUsd: number | null;
  headingId: string;
}) {
  const share = totalCostUsd && totalCostUsd > 0 ? outside.costUsd / totalCostUsd : null;
  return (
    <section className="sources-group sources-outside" aria-labelledby={headingId}>
      <header className="sources-group__head">
        <h2 id={headingId}>Сборщики вне реестра</h2>
        <span>{countLabel(outside.items.length, collectorForms)}</span>
        <span className="sources-group__sum">
          {formatUsd(outside.costUsd)}
          {share !== null && <> · {shareLabel(share)} всего расхода</>}
        </span>
      </header>
      <p className="sources-outside__hint">
        Эти сборщики тратят квоту провайдеров, но не входят в список источников выше. Расход за 30 дней входит
        в итоги.
      </p>
      {outside.items.length === 0 ? (
        <p className="sources-outside__empty">За 30 дней таких вызовов не было.</p>
      ) : (
        <ul className="sources-rows">
          {outside.items.map(item => (
            <li key={item.label} className="sources-outside__row">
              <div className="sources-outside__name">
                <strong>{item.label}</strong>
                {item.sources > 1 && <span>{countLabel(item.sources, variantForms)}</span>}
              </div>
              <div className="sources-outside__load">
                <span>{countLabel(item.requests, requestForms)}</span>
                <span>{formatBytes(item.trafficBytes)}</span>
                {item.failed > 0 && (
                  <span className="sources-cell__warn">неудачных: {formatNumber(item.failed)}</span>
                )}
              </div>
              <div className="sources-outside__cost">
                <strong>{formatUsd(item.costUsd)}</strong>
                <span>{shareLabel(item.share)} всего расхода</span>
                <span
                  className="sources-outside__bar"
                  aria-hidden="true"
                  style={{ width: `${Math.min(100, Math.round((item.share ?? 0) * 100))}%` }}
                />
              </div>
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}
