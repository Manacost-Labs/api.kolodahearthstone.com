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
import { catalogHref } from '@/lib/catalog-state';
import { bgStatsLabel } from '@/lib/navigation';
import {
  charLength,
  createCardSearcher,
  minQueryLength,
  singleMatch,
  type CardSearchResult,
  type CardSearchState,
} from '@/lib/card-search';
import { buildPaletteIndex, matchEntries } from '@/lib/palette-index';
import { groupLabelOf, sourceModules, statsHref } from '@/lib/stats-sections';
import { useStatsRegistry } from './useStatsRegistry';
import { withLangParam } from '@/lib/card-locale';
import { Artwork } from './Artwork';
import type { Row } from '@/lib/types';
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
  // Last: Enter on an empty palette must not start creating a card (and does nothing at all, see onKeyDown).
  { key: 'action:new', label: 'Добавить карту', href: '/?action=new', icon: 'plus' },
];

/** Cards shown per section: three keep the palette short on a phone; «Все N в разделе» opens the rest. */
const CARDS_PER_SECTION = 3;

/** One search over every catalogue section (E26 R3 `card_search`); stale answers never reach the list. */
function useCardSearch(query: string): CardSearchState {
  const [state, setState] = useState<CardSearchState>({ status: 'idle' });
  const searcher = useRef<ReturnType<typeof createCardSearcher> | null>(null);
  useEffect(() => {
    const own = createCardSearcher({ onState: setState, limit: CARDS_PER_SECTION });
    searcher.current = own;
    return () => own.cancel();
  }, []);
  useEffect(() => {
    searcher.current?.input(query);
  }, [query]);
  return state;
}

export function CommandPalette({
  catalogUrl,
  categoryLinks,
  categoryName,
  onNavigate,
  onClose,
}: {
  catalogUrl: string;
  categoryLinks: [string, string][];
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
  const trimmed = query.trim();
  const search = useCardSearch(query);
  const enough = charLength(trimmed) >= minQueryLength;
  // An answer to an older text is not shown (and Enter does not act on it) while the new one is awaited.
  const result: CardSearchResult | null =
    search.status === 'ready' && search.result.query === trimmed ? search.result : null;
  const failed = enough && search.status === 'error' && search.query === trimmed;
  const pending = enough && !result && !failed;
  const withLang = (href: string) => withLangParam(href, lang);
  // Names in the chosen language once their translation is loaded (the same cache as the catalogue);
  // until then, and for a card without a translation, the panel's name.
  const cardRows: Row[] = (result?.sections ?? []).flatMap(section =>
    section.items.map(card => ({ card_id: card.cardId, dbf: card.dbf }) as Row),
  );
  const locales = useRowLocales(cardRows, lang);
  let shown = 0;
  const cardItems: Item[] = (result?.sections ?? []).flatMap(section => [
    ...section.items.map((card): Item => {
      const entry = cardRows[shown] ? locales.of(cardRows[shown]) : null;
      shown += 1;
      return {
        key: 'card:' + section.cardType + ':' + card.key,
        label: entry?.state === 'ok' ? entry.value.name : card.name,
        hint: [section.label, card.cardId].filter(Boolean).join(' · '),
        // The card opens on the language the lists show.
        href: withLang(card.href),
        images: card.image ? [card.image] : undefined,
      };
    }),
    ...(section.total > section.items.length
      ? [
          {
            key: 'more:' + section.cardType,
            label: `Все ${section.total} в разделе «${section.label}»`,
            href: withLang(section.href),
            icon: 'search' as const,
          },
        ]
      : []),
  ]);
  const registry = useStatsRegistry();
  const index = buildPaletteIndex(catalogUrl, categoryLinks);
  const sectionItems: Item[] = [
    ...matchEntries(index, query).map((entry): Item => ({
      key: entry.key,
      label: entry.label,
      hint: entry.hint,
      href: entry.href,
      catalog: entry.catalog,
    })),
    // Statistics modules join once the visitor types, so the opening list stays short.
    // The source modules are tabs of «Источники данных», which the index lists itself.
    ...matchEntries(
      trimmed
        ? Object.entries(registry)
            .filter(([key]) => !sourceModules.some(item => item.key === key))
            .map(([key, module]) => ({
              key: 'stats:' + key,
              label: module.title,
              hint: groupLabelOf(key, registry),
              href: statsHref(key),
              synonyms: [],
            }))
        : [],
      query,
    ),
  ];
  // With a query, offer to run it in each list that has its own search; without one, shortcuts.
  const q = encodeURIComponent(trimmed);
  const actionItems: Item[] = enough
    ? [
        {
          key: 'find:catalog',
          label: `Найти «${trimmed}» в каталоге`,
          hint: categoryName,
          href: withLang(catalogHref(catalogUrl.split('?')[1] || '', { q: trimmed })),
          icon: 'search',
        },
        {
          key: 'find:bg_heroes',
          label: `Найти «${trimmed}» среди героев БГ`,
          hint: bgStatsLabel,
          href: `/?action=analytics&stats=bg_heroes&rows_q=${q}`,
          icon: 'search',
        },
        {
          key: 'find:archetypes',
          label: `Найти «${trimmed}» в архетипах`,
          hint: 'Статистика',
          href: `/?action=analytics&stats=archetypes&rows_q=${q}`,
          icon: 'search',
        },
        {
          key: 'find:runs',
          label: `Найти «${trimmed}» в запусках источников`,
          hint: 'Источники данных',
          href: '/?action=sources&tab=runs&q=' + q,
          icon: 'search',
        },
        {
          key: 'find:sources',
          label: `Найти «${trimmed}» среди источников`,
          hint: 'Источники данных',
          href: '/?action=sources&rows_q=' + q,
          icon: 'search',
        },
      ]
    : quickActions;
  // Without a query the shortcuts lead; with one, matches lead and "search everywhere" closes the list.
  const groups = (
    trimmed
      ? [
          { id: 'sections', title: 'Разделы', items: sectionItems },
          { id: 'cards', title: 'Карты', items: cardItems },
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
  // Enter pressed before the cards arrived waits for them instead of opening the catalogue search.
  const enterWhenReady = useRef(false);
  /** The card of a single match, unless the visitor chose another row or a section answers the text. */
  const decide = (): Item | undefined => {
    const only = result && !sectionItems.length && !moved.current ? singleMatch(result) : null;
    return only ? { key: 'single', label: '', href: withLang(only) } : items[current];
  };
  const moved = useRef(false);
  useEffect(() => {
    if (enterWhenReady.current && !pending) {
      enterWhenReady.current = false;
      open(decide());
    }
  });
  const onKeyDown = (event: KeyboardEvent<HTMLInputElement>) => {
    const last = items.length - 1;
    if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {
      event.preventDefault();
      if (last < 0) return;
      moved.current = true;
      // A choice made after Enter replaces the deferred Enter: nothing opens by itself.
      enterWhenReady.current = false;
      const step = event.key === 'ArrowDown' ? 1 : -1;
      setActive((current + step + items.length) % items.length);
    } else if (event.key === 'Enter') {
      event.preventDefault();
      // An empty palette opens nothing: its first row is a shortcut, not an answer.
      if (!trimmed) return;
      // Waiting for the cards, the visitor's own choice by arrows opens at once; otherwise Enter waits.
      if (pending && !moved.current) enterWhenReady.current = true;
      else open(decide());
    }
  };

  const status = !enough
    ? 'Введите название или ID карты, чтобы искать во всех разделах.'
    : pending
      ? 'Ищем карты…'
      : failed
        ? 'Не удалось выполнить поиск карт.'
        : result?.total
          ? `Найдено карт: ${result.total} в разделах: ${result.sections.length}`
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
            // The server cuts the query at 100 characters; a longer one would wait for an answer to another text.
            maxLength={100}
            value={query}
            onChange={event => {
              setQuery(event.target.value);
              moved.current = false;
              enterWhenReady.current = false;
              setActive(0);
            }}
            onKeyDown={onKeyDown}
            ref={input}
          />
          {pending && <span className="palette-spinner" aria-hidden="true" />}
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
