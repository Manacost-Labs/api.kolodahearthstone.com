import type { ReactNode } from 'react';
import { ArrowSquareOutIcon } from '@phosphor-icons/react/dist/ssr/ArrowSquareOut';
import { TrayIcon } from '@phosphor-icons/react/dist/ssr/Tray';
import { Badge } from './varylo-ui/basic/Badge';
import { EmptyState as VaryloEmptyState } from './varylo-ui/data-display/EmptyState';
import {
  fieldLabel,
  formatDateTime,
  formatRelative,
  formatSchedule,
  formatValue,
  cellKind,
  parseDate,
  statusMeta,
  toneColor,
  type Tone,
  type ValueKind,
} from '@/lib/format';
import { decode, mediaUrl } from '@/lib/model';
import { ArchetypeName } from './ArchetypeName';
import { ClassName } from './ClassName';
import { CopyButton } from './CopyButton';
import { Thumb } from './Thumb';

const valueKinds: readonly string[] = [
  'text',
  'number',
  'percent',
  'date',
  'status',
  'boolean',
  'link',
  'image',
  'code',
  'card_type',
  'creature_type',
  'rarity',
  'class',
];
const isValueKind = (value: unknown): value is ValueKind =>
  typeof value === 'string' && valueKinds.includes(value);

export function StatusBadge({ value, label, tone }: { value?: unknown; label?: string; tone?: Tone }) {
  const meta = statusMeta(value);
  return (
    <Badge className="status-badge" size="sm" color={toneColor[tone ?? meta.tone]}>
      {label ?? meta.label}
    </Badge>
  );
}

// Exact UTC time in the tooltip; relative wording ("5 минут назад") when asked.
// The relative text depends on the clock, so server and client may differ by a minute.
// «01 окт. 2026 г., 16:03 UTC» breaks only between the day and the time: two lines at most in a narrow cell.
function splitDateTime(text: string): ReactNode {
  const at = text.lastIndexOf(', ');
  if (at < 0) return text;
  return (
    <>
      <span className="time-part">{text.slice(0, at + 1)}</span>{' '}
      <span className="time-part">{text.slice(at + 2)}</span>
    </>
  );
}

export function Time({ value, relative = false }: { value: unknown; relative?: boolean }) {
  const date = parseDate(value);
  if (!date) return <span className="value-empty">—</span>;
  const exact = formatDateTime(date);
  return (
    <time dateTime={date.toISOString()} title={exact} suppressHydrationWarning>
      {relative ? formatRelative(date) : splitDateTime(exact)}
    </time>
  );
}

/** A planned moment (next run): overdue plans are flagged instead of reading like history. */
export function ScheduleTime({ value }: { value: unknown }) {
  const date = parseDate(value);
  if (!date) return <span className="value-empty">—</span>;
  const { label, overdue } = formatSchedule(date);
  return (
    <time
      dateTime={date.toISOString()}
      title={formatDateTime(date)}
      className={overdue ? 'schedule-overdue' : undefined}
      suppressHydrationWarning
    >
      {label}
    </time>
  );
}

export function EmptyState({
  title,
  children,
  action,
}: {
  title: string;
  children?: ReactNode;
  action?: ReactNode;
}) {
  return (
    <VaryloEmptyState
      className="empty"
      icon={<TrayIcon size={24} aria-hidden="true" />}
      title={title}
      description={children}
      primaryAction={action}
    />
  );
}

export function KpiCard({
  label,
  value,
  hint,
  tone,
  pressed,
  onSelect,
}: {
  label: ReactNode;
  value: ReactNode;
  hint?: ReactNode;
  tone?: Tone;
  /** Makes the card a toggle that filters the list below it. */
  pressed?: boolean;
  onSelect?: () => void;
}) {
  if (onSelect)
    return (
      <button
        type="button"
        className="kpi kpi-filter"
        data-tone={tone && tone !== 'neutral' ? tone : undefined}
        aria-pressed={Boolean(pressed)}
        onClick={onSelect}
      >
        <span>{label}</span>
        <strong>{value}</strong>
        {hint && <small>{hint}</small>}
      </button>
    );
  return (
    <article className="kpi" data-tone={tone && tone !== 'neutral' ? tone : undefined}>
      <span>{label}</span>
      <strong>{value}</strong>
      {hint && <small>{hint}</small>}
    </article>
  );
}

const audioPattern = /\.(mp3|ogg|wav)(\?|$)/i;

/** Renders one field the same way everywhere: tables, record details and statistics extras. */
export function Value({
  value,
  name = '',
  kind,
  row,
}: {
  value: unknown;
  name?: string;
  kind?: string;
  /** The whole record, for fields that read a neighbour (the archetype icon reads `class_name`/`class`). */
  row?: Record<string, unknown>;
}) {
  const decoded = decode(value);
  if (decoded !== null && typeof decoded === 'object')
    return (
      <details className="nested-data">
        <summary>{Array.isArray(decoded) ? `${decoded.length} записей` : 'Объект'}</summary>
        <pre>{JSON.stringify(decoded, null, 2)}</pre>
      </details>
    );
  if (decoded === null || decoded === undefined || decoded === '')
    return <span className="value-empty">—</span>;
  const url = mediaUrl(decoded);
  if (url && audioPattern.test(url))
    // biome-ignore lint/a11y/useMediaCaption: card sound effects have no speech to caption
    return <audio aria-label="Аудиозапись" controls preload="none" src={url} />;
  // Archetype names (meta, HSGuru, decks): class icon and the Russian name with the English one below (#107).
  if (name === 'archetype' && typeof decoded === 'string')
    return <ArchetypeName name={decoded} classValue={row?.class_name ?? row?.class} />;
  // A deck code is a long base64 string: a button copies it, the text itself is never shown.
  if (kind === 'deck_code') return <CopyButton text value={String(decoded)} label="код колоды" />;
  const resolved = cellKind(isValueKind(kind) ? kind : undefined, name, decoded);
  switch (resolved) {
    case 'status':
      return <StatusBadge value={decoded} />;
    case 'class':
      return <ClassName value={decoded} />;
    case 'date':
      return <Time value={decoded} />;
    case 'code':
      return <code className="value-code">{String(decoded)}</code>;
    case 'number':
    case 'percent':
      return <span className="value-number">{formatValue(resolved, decoded)}</span>;
    case 'image':
      if (url) {
        // The row's own name makes a useful alt (and the monogram while loading); the column label is the fallback.
        const title = [row?.name_ru, row?.name, row?.hero].find(
          (item): item is string => typeof item === 'string' && item.trim() !== '',
        );
        return <Thumb url={url} alt={title?.trim() ?? (name ? fieldLabel(name) : 'Изображение')} />;
      }
      break;
    case 'link':
      if (url)
        return (
          <a className="value-link" href={url} target="_blank" rel="noopener noreferrer">
            <span>Открыть</span> <ArrowSquareOutIcon size={14} aria-hidden="true" />
          </a>
        );
      break;
  }
  if (url)
    return (
      <a className="value-link" href={url} target="_blank" rel="noopener noreferrer">
        {url}
      </a>
    );
  return <span>{formatValue(resolved, decoded)}</span>;
}
