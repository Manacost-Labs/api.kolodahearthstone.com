'use client';
import { useEffect, useId, useMemo, useState, type FocusEvent, type KeyboardEvent } from 'react';
import { MagnifyingGlassIcon } from '@phosphor-icons/react/dist/ssr/MagnifyingGlass';
import {
  announce,
  createSuggester,
  minQueryLength,
  type CardSuggestion,
  type SuggestState,
} from '@/lib/card-suggest';
import { TextInput } from '../varylo-ui/forms/TextInput';
import './card-name-suggest.css';

/**
 * The card-name field of «Статистика карты»: a WAI-ARIA combobox with a listbox of cards from the public
 * catalog. Without suggestions (short text, a failed request) it is the old field: type, press Enter.
 */
export function CardNameSuggest({
  id,
  value,
  placeholder,
  maxLength,
  onCommit,
}: {
  id: string;
  /** The committed name (from the URL). */
  value: string;
  placeholder?: string;
  maxLength?: number;
  /** Enter, blur, or a chosen suggestion. */
  onCommit: (name: string) => void;
}) {
  const listId = useId();
  const [text, setText] = useState(value);
  const [state, setState] = useState<SuggestState>({ status: 'idle' });
  const [open, setOpen] = useState(false);
  const [active, setActive] = useState(-1);
  const suggester = useMemo(() => createSuggester({ onState: setState }), []);
  useEffect(() => () => suggester.cancel(), [suggester]);
  // A reset or a link changes the URL value: the field follows it.
  useEffect(() => {
    setText(value);
    suggester.cancel();
    setState({ status: 'idle' });
    setOpen(false);
  }, [value, suggester]);

  const items: CardSuggestion[] = state.status === 'ready' ? state.items : [];
  const shown = open && items.length > 0;
  const optionId = (index: number) => `${listId}-${index}`;
  const message =
    state.status === 'ready' && text.trim().length >= minQueryLength
      ? announce(items.length, state.query)
      : '';

  const close = () => {
    setOpen(false);
    setActive(-1);
  };
  const choose = (item: CardSuggestion) => {
    suggester.cancel();
    setText(item.name);
    setState({ status: 'idle' });
    close();
    onCommit(item.name);
  };
  const move = (step: number) => {
    if (!items.length) return;
    setOpen(true);
    setActive(current => (current + step + items.length + (current < 0 && step < 0 ? 1 : 0)) % items.length);
  };

  return (
    <div className="card-suggest">
      <TextInput
        id={id}
        size="lg"
        name="card_name"
        type="search"
        role="combobox"
        autoComplete="off"
        aria-autocomplete="list"
        aria-expanded={shown}
        aria-controls={listId}
        aria-activedescendant={shown && active >= 0 ? optionId(active) : undefined}
        leftIcon={<MagnifyingGlassIcon size={18} aria-hidden="true" />}
        placeholder={placeholder}
        value={text}
        maxLength={maxLength}
        clearable
        labels={{ clear: 'Очистить' }}
        onChange={event => {
          setText(event.target.value);
          setActive(-1);
          setOpen(true);
          suggester.input(event.target.value);
        }}
        onFocus={() => {
          if (items.length) setOpen(true);
        }}
        onKeyDown={(event: KeyboardEvent<HTMLInputElement>) => {
          if (event.key === 'ArrowDown') {
            event.preventDefault();
            move(1);
          } else if (event.key === 'ArrowUp') {
            event.preventDefault();
            move(-1);
          } else if (event.key === 'Escape') {
            if (shown) {
              event.preventDefault();
              close();
            }
          } else if (event.key === 'Enter') {
            // A form with several text fields and no submit button does not submit on Enter by itself.
            event.preventDefault();
            if (shown && active >= 0) choose(items[active]);
            else {
              suggester.cancel();
              close();
              onCommit(event.currentTarget.value);
            }
          }
        }}
        onBlur={(event: FocusEvent<HTMLInputElement>) => {
          suggester.cancel();
          close();
          onCommit(event.currentTarget.value);
        }}
      />
      <div
        id={listId}
        role="listbox"
        aria-label="Подходящие карты"
        className="card-suggest__list"
        hidden={!shown}
        // The field keeps focus while the pointer picks an option.
        onMouseDown={event => event.preventDefault()}
      >
        {shown &&
          items.map((item, index) => (
            // biome-ignore lint/a11y/useFocusableInteractive lint/a11y/useKeyWithClickEvents: options of a combobox keep DOM focus on the input (aria-activedescendant).
            <div
              key={item.name}
              id={optionId(index)}
              role="option"
              aria-selected={index === active}
              className="card-suggest__option"
              data-active={index === active || undefined}
              onMouseMove={() => active !== index && setActive(index)}
              onClick={() => choose(item)}
            >
              {item.image ? (
                <img
                  className="card-suggest__thumb"
                  src={item.image}
                  alt=""
                  width={28}
                  height={38}
                  loading="lazy"
                  onError={event => event.currentTarget.setAttribute('hidden', '')}
                />
              ) : (
                <span className="card-suggest__thumb" aria-hidden="true" />
              )}
              <span className="card-suggest__names">
                <span className="card-suggest__ru">{item.name}</span>
                {item.nameEn && item.nameEn !== item.name && (
                  <span className="card-suggest__en">{item.nameEn}</span>
                )}
              </span>
              <span className="card-suggest__meta">
                {[item.cost === null ? '' : `${item.cost} маны`, item.type].filter(Boolean).join(' · ')}
              </span>
            </div>
          ))}
      </div>
      <span className="card-suggest__status" role="status" aria-live="polite">
        {message}
      </span>
    </div>
  );
}
