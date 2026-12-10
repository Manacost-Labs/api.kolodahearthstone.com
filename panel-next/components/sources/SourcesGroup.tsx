'use client';
import { useId, type ReactNode } from 'react';
import { CaretDownIcon } from '@phosphor-icons/react/dist/ssr/CaretDown';
import { formatNumber } from '@/lib/format';
import {
  costLabel,
  rowReason,
  spendLabel,
  storageLabel,
  usageLine,
  type SiteGroup,
  type SourceRow,
} from '@/lib/sources-view';
import { sourcesCount } from '@/lib/source-reason';
import { ScheduleTime, Time } from '../ui';
import { SourceStatus } from './SourceDetails';

function Cell({ label, className, children }: { label: string; className?: string; children: ReactNode }) {
  return (
    <div className={'sources-cell ' + (className ?? '')}>
      <span className="sources-cell__label">{label}</span>
      {children}
    </div>
  );
}

/** One source: what it is, its status with the reason, when it last worked, and (when counted) cost and volume. */
function Row({
  row,
  now,
  cost,
  storage,
  onOpen,
}: {
  row: SourceRow;
  now: number;
  cost: boolean;
  storage: boolean;
  onOpen: () => void;
}) {
  const reason = rowReason(row, now);
  const usage = usageLine(row);
  return (
    <li className="sources-row" data-status={row.status}>
      <Cell label="Источник" className="sources-cell--title">
        <button type="button" className="sources-row__open" aria-haspopup="dialog" onClick={onOpen}>
          {row.title}
        </button>
        <span className="sources-row__group">Раздел: {row.group}</span>
      </Cell>
      <Cell label="Статус" className="sources-cell--status">
        <SourceStatus row={row} />
        {reason && <span className="sources-row__reason">{reason}</span>}
      </Cell>
      <Cell label="Обновления" className="sources-cell--times">
        <span>Последний успех: {row.lastSuccessAt ? <Time value={row.lastSuccessAt} /> : 'ещё не было'}</span>
        <span className="sources-cell__next">
          Следующий запуск: {row.nextRunAt ? <ScheduleTime value={row.nextRunAt} /> : '—'}
        </span>
      </Cell>
      <Cell label="Как часто" className="sources-cell--when">
        {row.schedule || '—'}
      </Cell>
      {cost && (
        <Cell label="Расход за 30 дней" className="sources-cell--cost">
          <strong>{costLabel(row)}</strong>
          {usage && <span>{usage}</span>}
          {row.failed !== null && row.failed > 0 && (
            <span className="sources-cell__warn">неудачных: {formatNumber(row.failed)}</span>
          )}
        </Cell>
      )}
      {storage && (
        <Cell label="Объём данных" className="sources-cell--storage">
          {storageLabel(row.storageBytes)}
        </Cell>
      )}
    </li>
  );
}

/** A site: a header that folds the rows (a button with `aria-expanded`) and the rows themselves. */
export function SourcesGroup({
  group,
  expanded,
  onToggle,
  now,
  cost,
  storage,
  onOpen,
}: {
  group: SiteGroup;
  expanded: boolean;
  onToggle: () => void;
  now: number;
  cost: boolean;
  storage: boolean;
  onOpen: (id: string) => void;
}) {
  const id = useId();
  const sums: string[] = [];
  if (cost) sums.push(`расход: ${spendLabel(group.costUsd)}`);
  if (storage) sums.push(`объём: ${storageLabel(group.storageBytes)}`);
  return (
    <section className="sources-group" data-expanded={expanded}>
      <h2 className="sources-group__title">
        <button
          type="button"
          className="sources-group__head sources-group__toggle"
          aria-expanded={expanded}
          aria-controls={id}
          onClick={onToggle}
        >
          <CaretDownIcon className="sources-group__caret" size={16} aria-hidden="true" />
          <span className="sources-group__name">{group.name}</span>
          <span>
            {sourcesCount(group.total)}
            {group.rows.length < group.total && `, показано ${formatNumber(group.rows.length)}`}
          </span>
          {group.attention > 0 && <span data-warn>требуют внимания: {formatNumber(group.attention)}</span>}
          {group.oldestSuccessAt && (
            <span>
              самый давний успех: <Time value={group.oldestSuccessAt} />
            </span>
          )}
          {group.neverSucceeded > 0 && <span>без успешного сбора: {formatNumber(group.neverSucceeded)}</span>}
          {sums.length > 0 && <span className="sources-group__sum">{sums.join(' · ')}</span>}
        </button>
      </h2>
      <ul className="sources-rows" id={id} hidden={!expanded}>
        {group.rows.map(row => (
          <Row
            key={row.sourceId}
            row={row}
            now={now}
            cost={cost}
            storage={storage}
            onOpen={() => onOpen(row.sourceId)}
          />
        ))}
      </ul>
    </section>
  );
}
