// How fresh a set of data is, as one note shared by the tile on the Overview and the statistics page, so both
// say the same thing. The threshold is the `stale_after_hours` of the source of the set (module `sources`);
// the panel does not invent thresholds: without one, only the flags of the answer can raise a warning.
// Two different flags, two different notes: `meta.stale` says «the data is older than the API's threshold»
// («данные устарели»), `meta.stale_cache` says «the service did not answer, a saved copy is shown» («источник на резерве»).

import { parseDate } from './format.ts';

export type FreshnessTone = 'good' | 'warning' | 'neutral';
export type Freshness = {
  /** «данные 2-дневной давности», «данные устарели», «источник на резерве» (or the age and the reserve together). */
  label: string;
  tone: FreshnessTone;
  /** True when the data needs a warning: older than the threshold, flagged old by the API, or served from the reserve. */
  stale: boolean;
};

export type FreshnessInput = {
  /** The moment of the data (ISO string, ms or Date); null when the answer does not say. */
  asOf: string | number | Date | null | undefined;
  /** `stale_after_hours` of the source; null or absent when unknown. */
  staleAfterHours: number | null | undefined;
  /** The answer comes from the reserve: the service did not answer and a saved copy is shown (`meta.stale_cache`). */
  fallback?: boolean;
  /** The API itself calls the data older than its threshold (`meta.stale`); not a fallback. */
  flaggedOld?: boolean;
  now?: number;
};

const MINUTE = 60_000;
const HOUR = 60 * MINUTE;
const DAY = 24 * HOUR;
const reserve = 'источник на резерве';

/** «5-минутной», «30-часовой», «2-дневной»: the age as an adjective for «давности». */
function ageAdjective(ms: number): string {
  if (ms < HOUR) return `${Math.max(1, Math.round(ms / MINUTE))}-минутной`;
  if (ms < 48 * HOUR) return `${Math.round(ms / HOUR)}-часовой`;
  return `${Math.floor(ms / DAY)}-дневной`;
}

export function freshnessNote({
  asOf,
  staleAfterHours,
  fallback = false,
  flaggedOld = false,
  now = Date.now(),
}: FreshnessInput): Freshness {
  const at = asOf === null || asOf === undefined || asOf === '' ? NaN : (parseDate(asOf)?.getTime() ?? NaN);
  const known = Number.isFinite(at);
  const limit =
    typeof staleAfterHours === 'number' && Number.isFinite(staleAfterHours) && staleAfterHours > 0
      ? staleAfterHours * HOUR
      : null;
  const age = known ? Math.max(0, now - at) : null;
  const old = age !== null && limit !== null && age > limit;
  const parts: string[] = [];
  if (old && age !== null) parts.push(`данные ${ageAdjective(age)} давности`);
  // The API's flag only adds words when the panel's own age check (it knows the norm) did not already say it.
  else if (flaggedOld) parts.push('данные устарели');
  if (fallback) parts.push(reserve);
  if (parts.length) return { label: parts.join(' · '), tone: 'warning', stale: true };
  if (!known) return { label: 'дата данных не указана', tone: 'neutral', stale: false };
  if (limit === null) return { label: 'срок свежести не задан', tone: 'neutral', stale: false };
  return { label: 'данные свежие', tone: 'good', stale: false };
}

/** The flags of an analytics answer (`meta`) as the two inputs of the note; the tile and the page both read them here. */
export function freshnessFlags(meta: { stale?: unknown; stale_cache?: unknown } | null | undefined) {
  return { fallback: Boolean(meta?.stale_cache), flaggedOld: Boolean(meta?.stale) };
}
