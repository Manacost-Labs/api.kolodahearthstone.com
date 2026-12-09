'use client';
import { useEffect, useId, useRef, useState, type KeyboardEvent } from 'react';
import { ArrowElbowDownLeftIcon } from '@phosphor-icons/react/dist/ssr/ArrowElbowDownLeft';
import { MagnifyingGlassIcon } from '@phosphor-icons/react/dist/ssr/MagnifyingGlass';
import { ChartBarIcon } from '@phosphor-icons/react/dist/ssr/ChartBar';
import { DatabaseIcon } from '@phosphor-icons/react/dist/ssr/Database';
import { KeyIcon } from '@phosphor-icons/react/dist/ssr/Key';
import { PlugsConnectedIcon } from '@phosphor-icons/react/dist/ssr/PlugsConnected';
import { PlusIcon } from '@phosphor-icons/react/dist/ssr/Plus';
import { WarningIcon } from '@phosphor-icons/react/dist/ssr/Warning';
import { SquaresFourIcon } from '@phosphor-icons/react/dist/ssr/SquaresFour';
import { TranslateIcon } from '@phosphor-icons/react/dist/ssr/Translate';
import { cardHref, cardKey } from '@/lib/card-detail';
import { catalogHref } from '@/lib/catalog-state';
import { apiPath } from '@/lib/client';
import { groupLabelOf, sourceModules, statsHref } from '@/lib/stats-sections';
import { useStatsRegistry } from './useStatsRegistry';
import { normalizedCard } from '@/lib/model';
import { withLangParam, type CardLang } from '@/lib/card-locale';
import type { Row } from '@/lib/types';
import { Artwork } from './Artwork';
import { useLinkLang, useRowLocales } from './useCardLocale';
import { Modal } from './Modal';
import { PanelLink } from './WorkspaceNavigation';

type Item = {
  key: string;
  label: string;
  hint?: string;
  href: string;
  images?: string[];
  catalog?: boolean;
  icon?: 'search' | 'plus' | 'warning';
};
type Search = { status: 'idle' | 'loading' | 'done' | 'error'; items: Item[]; rows: Row[] };

const sectionIcons = [
  ['action=analytics', ChartBarIcon],
  ['action=sources', PlugsConnectedIcon],
  ['action=api_tokens', KeyIcon],
  ['action=wiki_terms', TranslateIcon],
] as const;
const actionIcons = { search: MagnifyingGlassIcon, plus: PlusIcon, warning: WarningIcon };
function SectionIcon({ item }: { item: Item }) {
  const Icon = item.icon
    ? actionIcons[item.icon]
    : item.catalog
      ? DatabaseIcon
      : (sectionIcons.find(([needle]) => item.href.includes(needle))?.[1] ?? SquaresFourIcon);
  return <Icon size={16} aria-hidden="true" />;
}

const quickActions: Item[] = [
  { key: 'action:new', label: 'Добавить карту', href: '/?action=new', icon: 'plus' },
  {
    key: 'action:fallback',
    label: 'Источники на резерве',
    hint: 'API отдаёт прошлый успешный набор',
    href: '/?action=sources&tab=runs&status=fallback',
    icon: 'warning',
  },
  {
    key: 'action:unavailable',
    label: 'Источники без данных',
    href: '/?action=sources&tab=runs&status=unavailable',
    icon: 'warning',
  },
  {
    key: 'action:attention',
    label: 'Источники: требуют внимания',
    href: '/?action=sources&rows=attention',
    icon: 'warning',
  },
];

const normalize = (value: string) => value.toLowerCase().replace(/ё/g, 'е').trim();
const MIN_QUERY = 2;

/** Searches the current category through the PHP bridge; stale requests are aborted. */
function useCardSearch(query: string, cardType: string, lang: CardLang): Search {
  const [search, setSearch] = useState<Search>({ status: 'idle', items: [], rows: [] });
  useEffect(() => {
    const q = query.trim();
    if (q.length < MIN_QUERY) {
      setSearch({ status: 'idle', items: [], rows: [] });
      return;
    }
    setSearch(previous => ({ status: 'loading', items: previous.items, rows: previous.rows }));
    const controller = new AbortController();
    const timer = setTimeout(async () => {
      try {
        const params = new URLSearchParams({ view: 'panel', action: 'list', q, per_page: '8' });
        if (cardType) params.set('card_type', cardType);
        const response = await fetch(`${apiPath}?${params}`, {
          cache: 'no-store',
          signal: controller.signal,
        });
        const payload = await response.json();
        if (!response.ok || !payload.ok) throw new Error('search failed');
        const tribes = (payload.tribes ?? {}) as Record<string, string>;
        const rows = (payload.records ?? []) as Row[];
        const items = rows.map(row => {
          const card = normalizedCard(row, cardType, tribes);
          const key = cardKey(row);
          return {
            key: 'card:' + key,
            label: card.name,
            hint: [card.tribe, card.id].filter(Boolean).join(' · '),
            // The card opens on the language the list shows.
            href: withLangParam(cardHref(cardType, key), lang),
            images: card.images,
          };
        });
        setSearch({ status: 'done', items, rows });
      } catch {
        if (!controller.signal.aborted) setSearch({ status: 'error', items: [], rows: [] });
      }
    }, 180);
    return () => {
      clearTimeout(timer);
      controller.abort();
    };
  }, [query, cardType, lang]);
  return search;
}

export function CommandPalette({
  sections,
  catalogUrl,
  cardType,
  categoryName,
  onNavigate,
  onClose,
}: {
  sections: [string, string][];
  catalogUrl: string;
  cardType: string;
  categoryName: string;
  onNavigate: (href: string, restoreCatalog: boolean) => void;
  onClose: () => void;
}) {
  const id = useId();
  const [query, setQuery] = useState('');
  const [active, setActive] = useState(0);
  const list = useRef<HTMLDivElement>(null);
  const input = useRef<HTMLInputElement>(null);
  const lang = useLinkLang();
  const found = useCardSearch(query, cardType, lang);
  // Names in the chosen language once their translation is loaded (the same cache as the catalogue);
  // until then, and for a card without a translation, the panel's name.
  const locales = useRowLocales(found.rows, lang);
  const cards = {
    ...found,
    items: found.items.map((item, index): Item => {
      const entry = found.rows[index] ? locales.of(found.rows[index]) : null;
      return entry?.state === 'ok' ? { ...item, label: entry.value.name } : item;
    }),
  };
  const registry = useStatsRegistry();
  const needle = normalize(query);
  const trimmed = query.trim();
  const sectionItems: Item[] = [
    ...sections.map(([href, name]): Item => ({
      key: 'section:' + href,
      label: name,
      href,
      catalog: href === catalogUrl,
    })),
    // Statistics modules join once the visitor types, so the opening list stays short.
    // The source modules are tabs of «Источники данных», which has its own entry above.
    ...(needle ? Object.entries(registry) : [])
      .filter(([key]) => !sourceModules.some(item => item.key === key))
      .map(([key, module]): Item => ({
        key: 'stats:' + key,
        label: module.title,
        hint: groupLabelOf(key, registry),
        href: statsHref(key),
      })),
  ].filter(item => normalize(item.label).includes(needle));
  // With a query, offer to run it in each list that has its own search; without one, shortcuts.
  const actionItems: Item[] =
    trimmed.length >= MIN_QUERY
      ? [
          {
            key: 'find:catalog',
            label: `Найти «${trimmed}» в каталоге`,
            hint: categoryName,
            href: withLangParam(catalogHref(catalogUrl.split('?')[1] || '', { q: trimmed }), lang),
            icon: 'search',
          },
          {
            key: 'find:runs',
            label: `Найти «${trimmed}» в запусках источников`,
            hint: 'Источники данных',
            href: '/?action=sources&tab=runs&q=' + encodeURIComponent(trimmed),
            icon: 'search',
          },
          {
            key: 'find:sources',
            label: `Найти «${trimmed}» среди источников`,
            hint: 'Источники данных',
            href: '/?action=sources&rows_q=' + encodeURIComponent(trimmed),
            icon: 'search',
          },
        ]
      : quickActions;
  // Without a query the shortcuts lead; with one, matches lead and "search everywhere" closes the list.
  const groups = (
    trimmed
      ? [
          { id: 'sections', title: 'Разделы', items: sectionItems },
          { id: 'cards', title: `Карты · ${categoryName}`, items: cards.items },
          { id: 'actions', title: 'Искать везде', items: actionItems },
        ]
      : [
          { id: 'actions', title: 'Быстрые действия', items: actionItems },
          { id: 'sections', title: 'Разделы', items: sectionItems },
        ]
  ).filter(group => group.items.length > 0);
  const items = groups.flatMap(group => group.items);
  const current = Math.min(active, Math.max(0, items.length - 1));
  const optionId = (index: number) => `${id}-option-${index}`;

  // The dialog has no close button; focus the search field as soon as it opens.
  useEffect(() => {
    const frame = requestAnimationFrame(() => input.current?.focus());
    return () => cancelAnimationFrame(frame);
  }, []);
  // Keep the highlighted option in view while moving with the arrows.
  useEffect(() => {
    list.current?.querySelector(`[id="${optionId(current)}"]`)?.scrollIntoView({ block: 'nearest' });
  });

  const open = (item: Item | undefined) => {
    if (!item) return;
    onClose();
    onNavigate(item.href, Boolean(item.catalog));
  };
  const onKeyDown = (event: KeyboardEvent<HTMLInputElement>) => {
    const last = items.length - 1;
    if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {
      event.preventDefault();
      if (last < 0) return;
      const step = event.key === 'ArrowDown' ? 1 : -1;
      setActive((current + step + items.length) % items.length);
    } else if (event.key === 'Enter') {
      event.preventDefault();
      open(items[current]);
    }
  };

  const status =
    query.trim().length < MIN_QUERY
      ? 'Введите название или ID карты, чтобы искать в разделе.'
      : cards.status === 'loading'
        ? 'Ищем карты…'
        : cards.status === 'error'
          ? 'Не удалось выполнить поиск карт.'
          : cards.items.length
            ? `Найдено карт: ${cards.items.length}`
            : 'Карт с таким названием нет.';

  const option = (item: Item, index: number) => (
    <PanelLink
      key={item.key}
      id={optionId(index)}
      role="option"
      tabIndex={-1}
      aria-selected={index === current}
      className="palette-option"
      prefetch={false}
      href={item.href}
      restoreCatalog={item.catalog}
      onMouseMove={() => {
        if (index !== current) setActive(index);
      }}
      onClick={onClose}
    >
      {item.images ? (
        <span className="palette-thumb">
          <Artwork urls={item.images} />
        </span>
      ) : (
        <span className="palette-icon">
          <SectionIcon item={item} />
        </span>
      )}
      <span className="palette-label">
        <strong>{item.label}</strong>
        {item.hint && <small>{item.hint}</small>}
      </span>
      <ArrowElbowDownLeftIcon className="palette-enter" size={14} aria-hidden="true" />
    </PanelLink>
  );

  return (
    <Modal title="Быстрый переход" onClose={onClose} bare>
      <div className="palette">
        <label className="palette-search">
          <MagnifyingGlassIcon size={18} aria-hidden="true" />
          <input
            type="search"
            role="combobox"
            aria-label="Найти раздел или карту"
            aria-expanded={items.length > 0}
            aria-controls={`${id}-list`}
            aria-activedescendant={items.length ? optionId(current) : undefined}
            aria-autocomplete="list"
            placeholder="Раздел, название карты или ID…"
            autoComplete="off"
            spellCheck={false}
            value={query}
            onChange={event => {
              setQuery(event.target.value);
              setActive(0);
            }}
            onKeyDown={onKeyDown}
            ref={input}
          />
          {cards.status === 'loading' && <span className="palette-spinner" aria-hidden="true" />}
          <button type="button" className="palette-close" aria-label="Закрыть" onClick={onClose}>
            Esc
          </button>
        </label>
        <div className="palette-list" id={`${id}-list`} role="listbox" aria-label="Результаты" ref={list}>
          {groups.map((group, groupIndex) => {
            const offset = groups.slice(0, groupIndex).reduce((total, g) => total + g.items.length, 0);
            return (
              <div key={group.id} role="group" aria-labelledby={`${id}-${group.id}`}>
                <div className="palette-group" id={`${id}-${group.id}`} role="presentation">
                  {group.title}
                </div>
                {group.items.map((item, index) => option(item, offset + index))}
              </div>
            );
          })}
        </div>
        <p className="palette-status" role="status">
          {status}
        </p>
        <footer className="palette-keys" aria-hidden="true">
          <span>
            <kbd>↑</kbd>
            <kbd>↓</kbd> выбрать
          </span>
          <span>
            <kbd>Enter</kbd> открыть
          </span>
          <span>
            <kbd>Esc</kbd> закрыть
          </span>
        </footer>
      </div>
    </Modal>
  );
}
