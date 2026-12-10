'use client';

import { useSyncExternalStore } from 'react';
import { formatAge, formatLocalDateTime, formatSchedule } from '@/lib/format';
import './local-time.css';

const MINUTE = 60_000;
const subscribe = (notify: () => void) => {
  const timer = setInterval(notify, MINUTE);
  return () => clearInterval(timer);
};
const serverSnapshot = () => '';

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
  const snapshot = useSyncExternalStore(
    subscribe,
    () => {
      const now = Date.now();
      const zone = Intl.DateTimeFormat().resolvedOptions().timeZone;
      const plan = schedule ? formatSchedule(iso, now) : null;
      const age = plan ? plan.label : formatAge(iso, now, zone);
      // An overdue plan keeps its warning wording only: the missed moment is in the tooltip.
      return `${age}\u0000${plan?.overdue ? '' : formatLocalDateTime(iso, zone, now)}`;
    },
    serverSnapshot,
  );
  if (!snapshot)
    return (
      <span className="local-time-age" suppressHydrationWarning>
        {fallback}
      </span>
    );
  const [age, absolute] = snapshot.split('\u0000');
  return (
    <>
      <span className="local-time-age">{age}</span>
      {absolute ? (
        <>
          {' '}
          <span className="local-time-abs">{absolute}</span>
        </>
      ) : null}
    </>
  );
}
