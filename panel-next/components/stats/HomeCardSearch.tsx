'use client';
import {
  useCallback,
  useEffect,
  useId,
  useMemo,
  useRef,
  useState,
  type FocusEvent,
  type KeyboardEvent,
  type ReactNode,
} from 'react';
import { useRouter } from 'next/navigation';
import { MagnifyingGlassIcon } from '@phosphor-icons/react/dist/ssr/MagnifyingGlass';
import {
  announce,
  createCardSearcher,
  isExact,
  minQueryLength,
  singleMatch,
  type CardSearchItem,
  type CardSearchResult,
  type CardSearchSection,
  type CardSearchState,
} from '@/lib/card-search';
import { TextInput } from '../varylo-ui/forms/TextInput';
import './home-card-search.css';

/** One selectable row of the list: a card, or the link to a whole section. */
type Entry = { id: string; href: string };

/**
 * «Найти карту» on the Overview: one field for every catalogue section (E26 S1a, contract `card_search`,
 * see lib/card-search.ts). A WAI-ARIA combobox: results grouped by section, arrows move, Enter opens the
 * highlighted row — or, with no highlight, the only / the only exact match, or the list of the best section.
 */
export function HomeCardSearch() {
  const router = useRouter();
  const uid = useId();
  const listId = `${uid}-list`;
  const root = useRef<HTMLDivElement>(null);
  const [text, setText] = useState('');
  const [state, setState] = useState<CardSearchState>({ status: 'idle' });
  const [open, setOpen] = useState(false);
  const [active, setActive] = useState(-1);
  // Enter pressed before the answer came: act on the answer of the current text when it arrives.
  const [enterWaits, setEnterWaits] = useState(false);
  const searcher = useMemo(() => createCardSearcher({ onState: setState }), []);
  useEffect(() => () => searcher.cancel(), [searcher]);

  const query = text.trim();
  const result = state.status === 'ready' && state.result.query === query ? state.result : null;
  const sections: CardSearchSection[] = result?.sections ?? [];
  const entries: Entry[] = sections.flatMap((section, index) => [
    ...section.items.map((item, at) => ({ id: `${uid}-${index}-${at}`, href: item.href })),
    { id: `${uid}-${index}-all`, href: section.href },
  ]);
  const hasList = open && sections.length > 0;
  const notFound = open && result !== null && result.total === 0;
  const failed = open && state.status === 'error' && state.query === query && query.length >= minQueryLength;
  const popup = hasList || notFound || failed;
  const message = result ? announce(result) : '';

  const go = useCallback(
    (href: string) => {
      searcher.cancel();
      setOpen(false);
      setActive(-1);
      router.push(href);
    },
    [router, searcher],
  );
  const enter = useCallback(
    (answer: CardSearchResult) => {
      const single = singleMatch(answer);
      if (single) go(single);
      else if (answer.sections.length) go(answer.sections[0].href);
    },
    [go],
  );
  useEffect(() => {
    if (enterWaits && result) {
      setEnterWaits(false);
      enter(result);
    }
  }, [enterWaits, result, enter]);

  const move = (step: number) => {
    if (!entries.length) return;
    setOpen(true);
    setActive(
      current => (current + step + entries.length + (current < 0 && step < 0 ? 1 : 0)) % entries.length,
    );
  };
  const onKeyDown = (event: KeyboardEvent<HTMLInputElement>) => {
    if (event.key === 'ArrowDown') {
      event.preventDefault();
      move(1);
    } else if (event.key === 'ArrowUp') {
      event.preventDefault();
      move(-1);
    } else if (event.key === 'Escape') {
      if (popup) {
        event.preventDefault();
        setOpen(false);
        setActive(-1);
      }
    } else if (event.key === 'Enter') {
      event.preventDefault();
      if (hasList && active >= 0) go(entries[active].href);
      else if (result) enter(result);
      else if (query.length >= minQueryLength) {
        setEnterWaits(true);
        searcher.retry();
      }
    }
  };
  // Focus may move to «Повторить» inside the field; leaving the whole field closes the list.
  const onBlur = (event: FocusEvent<HTMLDivElement>) => {
    if (!root.current?.contains(event.relatedTarget as Node | null)) {
      setOpen(false);
      setActive(-1);
    }
  };

  const entryId = (sectionIndex: number, at: number | 'all') => `${uid}-${sectionIndex}-${at}`;
  const option = (id: string, href: string, className: string, children: ReactNode, exact = false) => {
    const index = entries.findIndex(entry => entry.id === id);
    return (
      // biome-ignore lint/a11y/useFocusableInteractive lint/a11y/useKeyWithClickEvents: options of a combobox keep DOM focus on the input (aria-activedescendant).
      <div
        key={id}
        id={id}
        role="option"
        aria-selected={index === active}
        className={className}
        data-active={index === active || undefined}
        data-exact={exact || undefined}
        onMouseMove={() => active !== index && setActive(index)}
        onClick={() => go(href)}
      >
        {children}
      </div>
    );
  };
  const row = (item: CardSearchItem, id: string) =>
    option(
      id,
      item.href,
      'home-search__option',
      <>
        {item.image ? (
          <img
            className="home-search__thumb"
            src={item.image}
            alt=""
            width={28}
            height={38}
            loading="lazy"
            onError={event => event.currentTarget.setAttribute('hidden', '')}
          />
        ) : (
          <span className="home-search__thumb" aria-hidden="true" />
        )}
        <span className="home-search__name">{item.name}</span>
        <span className="home-search__meta">
          {[item.cardId, item.dbf === null ? '' : `DBF ${item.dbf}`].filter(Boolean).join(' · ')}
        </span>
      </>,
      result ? isExact(item, result.query) : false,
    );

  return (
    // biome-ignore lint/a11y/noStaticElementInteractions: focusout of the field and its «Повторить» button closes the list.
    <div className="home-search" ref={root} onBlur={onBlur} data-block="home-card-search">
      <label className="home-search__label" htmlFor={`${uid}-input`}>
        Найти карту
      </label>
      <TextInput
        id={`${uid}-input`}
        size="lg"
        type="search"
        role="combobox"
        autoComplete="off"
        aria-autocomplete="list"
        aria-expanded={hasList}
        aria-controls={listId}
        aria-activedescendant={hasList && active >= 0 ? entries[active]?.id : undefined}
        leftIcon={<MagnifyingGlassIcon size={18} aria-hidden="true" />}
        placeholder="Название, ID или DBF, в любом разделе"
        value={text}
        maxLength={100}
        clearable
        labels={{ clear: 'Очистить' }}
        onChange={event => {
          setText(event.target.value);
          setActive(-1);
          setOpen(true);
          setEnterWaits(false);
          searcher.input(event.target.value);
        }}
        onFocus={() => setOpen(true)}
        onKeyDown={onKeyDown}
      />
      {/* biome-ignore lint/a11y/noStaticElementInteractions: keeps the focus in the field while the pointer picks a row. */}
      <div
        className="home-search__popup"
        hidden={!popup}
        // The field keeps focus while the pointer picks a row.
        onMouseDown={event => {
          if (!(event.target as HTMLElement).closest('button')) event.preventDefault();
        }}
      >
        <div
          id={listId}
          role="listbox"
          aria-label="Найденные карты по разделам"
          className="home-search__list"
          hidden={!hasList}
        >
          {hasList &&
            sections.map((section, index) => (
              <div
                key={section.cardType || 'bg'}
                role="group"
                aria-labelledby={`${uid}-g${index}`}
                className="home-search__group"
              >
                <div id={`${uid}-g${index}`} className="home-search__group-head">
                  <span>{section.label}</span>
                  <span className="home-search__count">{section.total}</span>
                </div>
                {section.items.map((item, at) => row(item, entryId(index, at)))}
                {option(
                  entryId(index, 'all'),
                  section.href,
                  'home-search__all',
                  <>
                    Все {section.total} в разделе «{section.label}» <span aria-hidden="true">→</span>
                  </>,
                )}
              </div>
            ))}
        </div>
        {notFound && result ? (
          <p className="home-search__note" data-state="empty">
            Карта «{result.query}» не найдена ни в одном разделе
          </p>
        ) : null}
        {failed ? (
          <p className="home-search__note" data-state="error">
            <span>Поиск не ответил</span>
            <button type="button" className="button" onClick={() => searcher.retry()}>
              Повторить
            </button>
          </p>
        ) : null}
      </div>
      <span className="home-search__status" role="status" aria-live="polite">
        {message}
      </span>
    </div>
  );
}
