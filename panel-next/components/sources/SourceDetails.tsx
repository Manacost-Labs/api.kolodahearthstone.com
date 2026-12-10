'use client';
import Link from 'next/link';
import type { ReactNode } from 'react';
import { formatNumber, toneColor } from '@/lib/format';
import { formatDuration } from '@/lib/provider-usage';
import { costLabel, expiryLabel, storageLabel, thresholdLabel, type SourceRow } from '@/lib/sources-view';
import { Badge } from '../varylo-ui/basic/Badge';
import { ScheduleTime, Time } from '../ui';
import { Drawer } from '../varylo-ui/feedback/Drawer';

const safeUrl = (value: string): string | null => {
  try {
    const url = new URL(value);
    return url.protocol === 'https:' || url.protocol === 'http:' ? url.href : null;
  } catch {
    return null;
  }
};
const hostOf = (value: string): string => {
  try {
    return new URL(value).hostname;
  } catch {
    return '';
  }
};

/** A badge whose colour is the module's `tone` and whose words are its `status_label`; nothing is invented here. */
export function SourceStatus({ row }: { row: SourceRow }) {
  return (
    <Badge className="sources-status" size="sm" dot color={toneColor[row.tone]}>
      {row.statusLabel || '—'}
    </Badge>
  );
}

function Item({ term, children }: { term: string; children: ReactNode }) {
  return (
    <div className="sources-details__item">
      <dt>{term}</dt>
      <dd>{children}</dd>
    </div>
  );
}

/** The drawer of one source: where it comes from, how fresh it is, what it costs, and the way to its costs and runs. */
export function SourceDetails({
  row,
  open,
  now,
  onClose,
}: {
  row: SourceRow | null;
  open: boolean;
  now: number;
  onClose: () => void;
}) {
  const site = row ? safeUrl(row.siteUrl) : null;
  const page = row ? safeUrl(row.url) : null;
  const expiry = row ? expiryLabel(row, now) : null;
  return (
    <Drawer
      open={open}
      onOpenChange={value => !value && onClose()}
      size="md"
      title={row?.title}
      description={row ? `${row.siteName} · ${row.group}` : undefined}
      closeLabel="Закрыть"
      className="sources-drawer"
      layerClassName="record-drawer-layer"
      footer={
        row && (
          <div className="sources-details__links">
            <Link
              className="button"
              prefetch={false}
              href={'/?action=sources&tab=costs&source_id=' + encodeURIComponent(row.sourceId)}
            >
              Расходы по источнику
            </Link>
            <Link className="button secondary" prefetch={false} href="/?action=sources&tab=runs">
              Запуски
            </Link>
          </div>
        )
      }
    >
      {row && (
        <div className="sources-details">
          <p className="sources-details__what">{row.description}</p>
          <div className="sources-details__status">
            <SourceStatus row={row} />
          </div>
          <dl className="sources-details__list">
            <Item term="Откуда">
              {site ? (
                <a href={site} target="_blank" rel="noopener noreferrer">
                  {row.siteName} ({hostOf(site)})
                </a>
              ) : (
                row.siteName
              )}
              {page && (
                <>
                  <br />
                  <a href={page} target="_blank" rel="noopener noreferrer">
                    Открыть страницу источника
                  </a>
                </>
              )}
            </Item>
            <Item term="Как часто">{row.schedule || '—'}</Item>
            <Item term="Последний успех">
              {row.lastSuccessAt ? (
                <>
                  <Time value={row.lastSuccessAt} />
                </>
              ) : (
                'Ещё не было'
              )}
            </Item>
            <Item term="Следующий запуск">
              {row.nextRunAt ? (
                <>
                  <ScheduleTime value={row.nextRunAt} />
                </>
              ) : (
                '—'
              )}
            </Item>
            <Item term="Свежесть">
              {expiry ?? '—'}
              {row.staleAfterHours !== null && (
                <small> · порог устаревания: {thresholdLabel(row.staleAfterHours)}</small>
              )}
            </Item>
            <Item term="Последний прогон">{formatDuration(row.lastDurationMs)}</Item>
            <Item term="Запросов за 30 дней">{formatNumber(row.requests)}</Item>
            <Item term="Из них неудачных">{formatNumber(row.failed)}</Item>
            <Item term="Трафик за 30 дней">{storageLabel(row.trafficBytes)}</Item>
            <Item term="Расход за 30 дней">{costLabel(row)}</Item>
            <Item term="Объём данных">{storageLabel(row.storageBytes)}</Item>
          </dl>
        </div>
      )}
    </Drawer>
  );
}
