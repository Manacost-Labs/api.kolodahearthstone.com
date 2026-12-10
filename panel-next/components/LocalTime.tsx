'use client';

import { useSyncExternalStore } from 'react';
import { formatAgeParts, formatDateTime, formatLocalDateTime, formatSchedule } from '@/lib/format';
import './local-time.css';

const MINUTE = 60_000;
// One clock for every cell on the page: a single timer aligned to the start of the minute, one «now» that all
// cells read between ticks (so neighbours never disagree), and the viewer's zone resolved once.
const listeners = new Set<() => void>();
let current: number | null = null;
let timer: ReturnType<typeof setTimeout> | undefined;
let zone: string | undefined;
let cache = new Map<string, string>();

const now = () => {
  if (current === null) current = Date.now();
  return current;
};
const tick = () => {
  current = Date.now();
  cache = new Map();
  timer = setTimeout(tick, MINUTE - (current % MINUTE));
  for (const notify of listeners) notify();
};
const subscribe = (notify: () => void) => {
  listeners.add(notify);
  if (timer === undefined) {
    // First subscriber: a «now» memoised by a render that never mounted must not outlive it.
    current = Date.now();
    cache = new Map();
    timer = setTimeout(tick, MINUTE - (current % MINUTE));
  }
  return () => {
    listeners.delete(notify);
    if (listeners.size === 0) {
      clearTimeout(timer);
      timer = undefined;
      current = null;
      cache = new Map();
    }
  };
};
const serverSnapshot = () => '';
const viewerZone = () => {
  zone ??= Intl.DateTimeFormat().resolvedOptions().timeZone;
  return zone;
};

function snapshotOf(iso: string, schedule: boolean): string {
  const key = `${schedule ? 's' : 'a'}|${iso}`;
  const known = cache.get(key);
  if (known !== undefined) return known;
  const moment = now();
  const plan = schedule ? formatSchedule(iso, moment) : null;
  const parts = plan ? { text: plan.label, hasClock: false } : formatAgeParts(iso, moment, viewerZone());
  // An overdue plan keeps its warning wording only. «вчера, 11:45» already has the hours: the full part then
  // equals the date part. The tooltip gets the full local time and UTC.
  const full = plan?.overdue ? '' : formatLocalDateTime(iso, viewerZone(), moment, !parts.hasClock);
  const day = plan?.overdue ? '' : formatLocalDateTime(iso, viewerZone(), moment, false);
  const tip = plan?.overdue
    ? ''
    : `${formatLocalDateTime(iso, viewerZone(), moment)} · ${formatDateTime(iso)}`;
  const value = [parts.text, full, day, tip].join('\u0000');
  cache.set(key, value);
  return value;
}

/**
 * Age plus the clock of the viewer's time zone. The server and the first client render show `fallback`
 * (the zone is unknown there), so hydration matches; after mount the text is computed in the browser.
 * The snapshot is one string, so React compares it by value and re-renders only when the minute changes.
 */
export function LocalTime({
  iso,
  fallback,
  schedule = false,
}: {
  iso: string;
  fallback: string;
  schedule?: boolean;
}) {
  const snapshot = useSyncExternalStore(subscribe, () => snapshotOf(iso, schedule), serverSnapshot);
  if (!snapshot)
    return (
      <span className="local-time-age" suppressHydrationWarning>
        {fallback}
      </span>
    );
  const [age, full, day, tip] = snapshot.split('\u0000');
  return (
    <span className="local-time" title={tip || undefined}>
      <span className="local-time-age">{age}</span>
      {full ? (
        <>
          {' '}
          <span className="local-time-abs">
            <span className="local-time-full">{full}</span>
            <span className="local-time-day" aria-hidden="true">
              {day}
            </span>
          </span>
        </>
      ) : null}
    </span>
  );
}
