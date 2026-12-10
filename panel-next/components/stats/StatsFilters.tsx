'use client';
import { useEffect, useId, useRef, useState, type FocusEvent, type KeyboardEvent } from 'react';
import { CaretDownIcon } from '@phosphor-icons/react/dist/ssr/CaretDown';
import { FunnelSimpleIcon } from '@phosphor-icons/react/dist/ssr/FunnelSimple';
import { MagnifyingGlassIcon } from '@phosphor-icons/react/dist/ssr/MagnifyingGlass';
import { queryHref } from '@/lib/model';
import { formatNumber, optionLabel, paramHint, paramLabel, paramPlaceholder } from '@/lib/format';
import { usageSourceIds } from '@/lib/provider-usage';
import { defaultOf, isList, optionHints, optionValues, visibleParams, type Param } from '@/lib/stats-view';
import type { AnalyticsData, AnalyticsModule } from '@/lib/types';
import { Button } from '../varylo-ui/basic/Button';
import { CardNameSuggest } from './CardNameSuggest';
import { Select } from '../varylo-ui/forms/Select';
import { TextInput } from '../varylo-ui/forms/TextInput';
import './stats-filters.css';

type Changes = Record<string, string | number | null>;
const searchKeys = ['q', 'card_name'];
// Values that say what they are on their own («Вольный», «Алмаз 4–1», «24 часа», «от 500 игр»); the others get their filter's name.
// Sorting only arranges the table: it is neither a chip nor part of the count in «Фильтры (N)».
/** A chip says at most this many characters (a long source id would be wider than the phone); the title keeps all of it. */
const chipLimit = 28;
const viewKeys = ['sort', 'order'];
const selfNaming = [
  'format',
  'game_type',
  'format_name',
  'rank',
  'card_rank',
  'rank_range',
  'period',
  'card_period',
  'min_games',
  'mode',
  'rating',
  'class_name',
];
/**
 * The phone panel's state outlives the filters themselves: every change of the address rebuilds the page
 * (`key` in AnalyticsModulePage), and a panel that closed after each choice would have to be reopened for every filter.
 */
let phoneOpen = false;
let focusBack = false;
/** A tab switch starts from folded filters. */
export const closePhoneFilters = () => {
  phoneOpen = false;
  focusBack = false;
};
/** What a chip of the collapsed phone filters says about one selected value. */
function chipText(key: string, value: string): string {
  if (!selfNaming.includes(key) && !searchKeys.includes(key))
    return `${paramLabel(key)}: ${optionLabel(key, value)}`;
  if (key === 'min_games') return `от ${formatNumber(value)} игр`;
  if (searchKeys.includes(key)) return `«${value}»`;
  const label = optionLabel(key, value);
  return /^\d+$/.test(label) || key === 'source_id' ? `${paramLabel(key)}: ${label}` : label;
}
// Shown on the empty «Статистика карты»: Russian names, as the statistics are stored under them.
const cardExamples = ['Маг крови Талнос', 'Огненный шар', 'Король-лич', 'Ониксия'];

/** One card of filters: lists apply on choosing, typed fields on Enter or when the field loses focus. */
export function StatsFilters({
  definition,
  data,
  query,
  changed,
  onChange,
  onReset,
}: {
  definition?: AnalyticsModule;
  data?: AnalyticsData;
  query: URLSearchParams;
  changed: boolean;
  onChange: (changes: Changes) => void;
  onReset: () => void;
}) {
  const base = useId();
  // Enter and the blur that follows it must not ask twice for the same value.
  const sent = useRef<Record<string, string>>({});
  // On a phone the fields hide behind «Фильтры (N)»; from 601 px the form is always open and this is not drawn.
  const [open, setOpenState] = useState(() => phoneOpen);
  const setOpen = (next: boolean) => {
    phoneOpen = next;
    setOpenState(next);
  };
  const toggle = useRef<HTMLButtonElement>(null);
  // The page was rebuilt by a change made inside the open panel: the focus is back on its button, not on the body.
  useEffect(() => {
    if (!focusBack) return;
    focusBack = false;
    toggle.current?.focus();
  }, []);
  const apply: typeof onChange = changes => {
    if (phoneOpen) focusBack = true;
    onChange(changes);
  };
  const fields = visibleParams(definition);
  if (!fields.length) return null;
  const current = (key: string, param: Param) => query.get(key) ?? defaultOf(param);
  const commit = (key: string, param: Param, raw: string) => {
    let value = raw.trim();
    if (param.type === 'int' && value) {
      const number = Math.floor(Number(value));
      if (!Number.isFinite(number)) return;
      value = String(Math.min(param.max ?? number, Math.max(param.min ?? number, number)));
    }
    if (value === (sent.current[key] ?? current(key, param))) return;
    sent.current[key] = value;
    apply({ [key]: value || null, page: null });
  };
  // What the filters read now (defaults included: they apply), one chip per value.
  const chips = fields
    .filter(([key]) => !viewKeys.includes(key))
    .map(([key, param]) => [key, current(key, param).trim()] as const)
    .filter(([, value]) => value)
    .map(([key, value]) => ({ key, text: chipText(key, value) }));
  const typed = (key: string, param: Param, id: string) => {
    const search = searchKeys.includes(key);
    if (key === 'card_name')
      return (
        <CardNameSuggest
          id={id}
          value={current(key, param)}
          placeholder="Название карты"
          maxLength={param.max && param.type !== 'int' ? param.max : undefined}
          onCommit={value => commit(key, param, value)}
        />
      );
    // «Источник» of the costs: the ids the ledger answered with are offered as completions, any id can be typed.
    const suggestions = key === 'source_id' ? usageSourceIds(data?.provider_usage) : [];
    return (
      <>
        <TextInput
          id={id}
          size="lg"
          name={key}
          list={suggestions.length ? `${id}-list` : undefined}
          type={search ? 'search' : 'text'}
          inputMode={param.type === 'int' ? 'numeric' : undefined}
          leftIcon={search ? <MagnifyingGlassIcon size={18} aria-hidden="true" /> : undefined}
          placeholder={
            key === 'q'
              ? 'Название или часть названия'
              : key === 'card_name'
                ? 'Название карты'
                : paramPlaceholder(key)
          }
          defaultValue={current(key, param)}
          maxLength={param.max && param.type !== 'int' ? param.max : undefined}
          clearable={search}
          labels={{ clear: 'Очистить' }}
          onKeyDown={(event: KeyboardEvent<HTMLInputElement>) => {
            // A form with several text fields and no submit button does not submit on Enter by itself.
            if (event.key === 'Enter') commit(key, param, event.currentTarget.value);
          }}
          onBlur={(event: FocusEvent<HTMLInputElement>) => commit(key, param, event.currentTarget.value)}
        />
        {suggestions.length > 0 && (
          <datalist id={`${id}-list`}>
            {suggestions.map(value => (
              <option key={value} value={value} />
            ))}
          </datalist>
        )}
      </>
    );
  };
  // A suggestion list closes on its own Escape first; the next one folds the panel. After a choice the focus is on the
  // «Фильтры» button (outside the form), so it folds the panel too.
  const foldOnEscape = (event: KeyboardEvent) => {
    if (event.key !== 'Escape' || event.defaultPrevented || !open) return;
    setOpen(false);
    toggle.current?.focus();
  };
  const formId = `${base}-form`;
  return (
    <div className="stats-filters-block" data-open={open || undefined}>
      <div className="stats-filters-toggle">
        <button
          type="button"
          className="stats-filters-toggle__button"
          aria-expanded={open}
          aria-controls={formId}
          ref={toggle}
          onKeyDown={foldOnEscape}
          onClick={() => setOpen(!open)}
        >
          <FunnelSimpleIcon size={18} aria-hidden="true" />
          <span>{chips.length ? `Фильтры (${chips.length})` : 'Фильтры'}</span>
          <CaretDownIcon size={16} aria-hidden="true" className="stats-filters-toggle__caret" />
        </button>
        {!open && chips.length > 0 && (
          <ul className="stats-chips" aria-label="Выбранные фильтры">
            {chips.map(chip => (
              <li key={chip.key} data-chip={chip.key} title={chip.text}>
                {chip.text.length > chipLimit ? `${chip.text.slice(0, chipLimit - 1)}…` : chip.text}
              </li>
            ))}
          </ul>
        )}
      </div>
      <form
        id={formId}
        className="stats-filters"
        onSubmit={event => event.preventDefault()}
        onKeyDown={foldOnEscape}
      >
        {fields.map(([key, param]) => {
          const id = `${base}-${key}`;
          const list = isList(key, param, data);
          const wide = searchKeys.includes(key);
          return (
            <div className="stats-field" data-wide={wide || undefined} key={key}>
              <label id={`${id}-label`} htmlFor={id}>
                {paramLabel(key)}
              </label>
              {list ? (
                <Select
                  id={id}
                  size="lg"
                  aria-labelledby={`${id}-label`}
                  value={current(key, param)}
                  onValueChange={value => apply({ [key]: value, page: null })}
                  placeholder="Все"
                  options={optionValues(key, param, data, current(key, param)).map(value => ({
                    value,
                    label: optionLabel(key, value),
                    description: optionHints(key, data)[value],
                  }))}
                />
              ) : wide ? (
                <div className="stats-search">
                  {typed(key, param, id)}
                  <Button
                    type="button"
                    size="lg"
                    variant="secondary"
                    onClick={() => {
                      const input = document.getElementById(id) as HTMLInputElement | null;
                      if (input) commit(key, param, input.value);
                    }}
                  >
                    Найти
                  </Button>
                </div>
              ) : (
                typed(key, param, id)
              )}
              {paramHint(key) && !list && <small>{paramHint(key)}</small>}
              {key === 'card_name' && !current(key, param).trim() && (
                <div className="stats-examples">
                  <small>Начните вводить название (от двух букв) или откройте пример:</small>
                  {cardExamples.map(name => (
                    <a
                      key={name}
                      href={queryHref(query.toString(), { card_name: name, page: null })}
                      onClick={event => {
                        if (event.metaKey || event.ctrlKey || event.shiftKey || event.button !== 0) return;
                        event.preventDefault();
                        commit(key, param, name);
                      }}
                    >
                      {name}
                    </a>
                  ))}
                </div>
              )}
            </div>
          );
        })}
        <div className="stats-reset" hidden={!changed}>
          <Button
            type="button"
            variant="ghost"
            size="lg"
            onClick={() => {
              sent.current = {};
              onReset();
            }}
          >
            Сбросить
          </Button>
        </div>
      </form>
    </div>
  );
}
