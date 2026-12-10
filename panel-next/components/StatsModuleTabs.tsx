'use client';
import { useRouter, useSearchParams } from 'next/navigation';
import { useTransition } from 'react';
import { paramLabel } from '@/lib/format';
import { groupTabs, otherGroup, placeOf, tabLink } from '@/lib/stats-sections';
import type { AnalyticsModule } from '@/lib/types';
import { closePhoneFilters } from './stats/StatsFilters';
import { Tabs } from './varylo-ui/navigation/Tabs';
import './stats/stats-filters.css';

/** What the last tab switch kept and left out; shown once, on the page that switch opened. */
type CarryNote = { href: string; kept: string[]; dropped: string[] };
let lastNote: CarryNote | null = null;

/** The query part of an address, in one canonical order, to tell whether the page is still the one the switch opened. */
const queryOf = (address: string) => {
  const params = new URLSearchParams(address.split('?')[1] ?? '');
  params.sort();
  return params.toString();
};
const names = (keys: string[]) => keys.map(key => paramLabel(key)).join(', ');

/**
 * Tabs of the statistics modules that share the current group. A group of one module, and the
 * monitoring pages, have nothing to switch between, so nothing is drawn. Switching keeps the filters the
 * new tab also has (format, rank, period, minimum games…) and says which ones it had to leave out.
 */
export function StatsModuleTabs({
  modules,
  module,
}: {
  modules: Record<string, AnalyticsModule>;
  module: string;
  /** Kept for callers that still pass it; the tabs navigate themselves, because only they know what to carry. */
  onSelect?: (key: string) => void;
}) {
  const router = useRouter();
  const search = useSearchParams();
  const [pending, start] = useTransition();
  const place = placeOf(module, modules);
  if (place.section !== 'statistics') return null;
  const group = place.group.key === 'other' ? (otherGroup(modules) ?? place.group) : place.group;
  const tabs = groupTabs(group, modules);
  if (tabs.length < 2) return null;
  const note = lastNote && queryOf(lastNote.href) === queryOf('?' + search.toString()) ? lastNote : null;
  return (
    <>
      <Tabs
        className="stats-tabs"
        variant="pills"
        label={`Наборы статистики: ${group.label}`}
        value={module}
        aria-busy={pending}
        onValueChange={key => {
          const { href, dropped } = tabLink(key, new URLSearchParams(search.toString()), modules, module);
          const kept = [...new URLSearchParams(href.split('?')[1] ?? '').keys()].filter(
            name => name !== 'action' && name !== 'stats',
          );
          closePhoneFilters();
          lastNote = dropped.length ? { href, kept, dropped } : null;
          start(() => router.push(href));
        }}
        items={tabs.map(tab => ({ value: tab.key, label: tab.label }))}
      />
      {note && (
        <p className="stats-carry-note" role="status" data-carry-note>
          Не применяется на этой вкладке и убрано: {names(note.dropped)}.
          {note.kept.length > 0 && <> Сохранено: {names(note.kept)}.</>}
        </p>
      )}
    </>
  );
}
