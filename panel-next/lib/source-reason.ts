// Why a source needs attention and how long ago it last worked, as one short Russian line. Shared by the
// Overview (block «Сбор данных») and, later, the list of sources: both must say the same thing about a source.
// Pure functions of a row of the module `sources` (`panel/lib/source_inventory.php`) and `now`; nothing here
// invents a fact the row does not carry (no row field for the time of a failed run: the line names the last success).
import { countLabel, parseDate } from './format.ts';

export type SourceReason = {
  /** «не обновлялось 9 дн. · норма — раз в 30 ч»; never empty. */
  text: string;
  /** Milliseconds since the last success, or null when the source never succeeded (or the row does not say). */
  age: number | null;
};

const MINUTE = 60_000;
const HOUR = 60 * MINUTE;
const DAY = 24 * HOUR;

const number = (value: unknown): number | null => {
  const parsed = typeof value === 'string' && value.trim() !== '' ? Number(value) : value;
  return typeof parsed === 'number' && Number.isFinite(parsed) ? parsed : null;
};

/** A span of time as a short phrase: «40 мин», «3 ч», «9 дн.», «4 мес.». Spans under a minute read «меньше минуты». */
export function durationLabel(ms: number): string {
  const span = Math.max(0, ms);
  if (span < MINUTE) return 'меньше минуты';
  if (span < HOUR) return `${Math.round(span / MINUTE)} мин`;
  if (span < 48 * HOUR) return `${Math.round(span / HOUR)} ч`;
  if (span < 90 * DAY) return `${Math.round(span / DAY)} дн.`;
  return `${Math.round(span / (30 * DAY))} мес.`;
}

/** The normal gap between successes (`stale_after_hours`), as «30 ч» or «5 дн.». */
function normLabel(hours: number): string {
  return hours <= 48 ? `${Math.round(hours)} ч` : `${Math.round(hours / 24)} дн.`;
}

/** Milliseconds since `last_success_at`; null when the row has none. A moment in the future counts as just now. */
export function sourceAge(row: Record<string, unknown>, now: number = Date.now()): number | null {
  const date = parseDate(row.last_success_at);
  return date ? Math.max(0, now - date.getTime()) : null;
}

export function sourceReason(row: Record<string, unknown>, now: number = Date.now()): SourceReason {
  const age = sourceAge(row, now);
  const hours = number(row.stale_after_hours);
  const norm = hours !== null && hours > 0 ? ` · норма — раз в ${normLabel(hours)}` : '';
  const since = age === null ? '' : ` · успешный сбор ${durationLabel(age)} назад`;
  const updated = age === null ? '' : ` · обновлялось ${durationLabel(age)} назад`;
  const status = typeof row.status === 'string' ? row.status.trim() : '';
  switch (status) {
    case 'missing':
      return { text: 'данных ещё нет', age };
    case 'stale':
      return {
        text: (age === null ? 'данные устарели' : `не обновлялось ${durationLabel(age)}`) + norm,
        age,
      };
    case 'degraded':
      return { text: 'последний запуск с ошибкой' + since, age };
    case 'waiting':
      return { text: 'ждём публикацию у источника' + updated, age };
    case 'provisional':
      return { text: 'предварительные данные' + updated, age };
    case 'disabled':
      return { text: 'источник отключён', age };
    case 'ok':
      return { text: age === null ? 'работает' : `обновлялось ${durationLabel(age)} назад`, age };
    default:
      return { text: age === null ? 'состояние неизвестно' : `обновлялось ${durationLabel(age)} назад`, age };
  }
}

/** «17 источников» for a group line. */
export const sourcesCount = (value: number): string =>
  countLabel(value, { one: 'источник', few: 'источника', many: 'источников' });
