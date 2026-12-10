'use client';
import { useId, useRef, type FocusEvent, type KeyboardEvent } from 'react';
import { MagnifyingGlassIcon } from '@phosphor-icons/react/dist/ssr/MagnifyingGlass';
import { queryHref } from '@/lib/model';
import { optionLabel, paramHint, paramLabel, paramPlaceholder } from '@/lib/format';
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
    onChange({ [key]: value || null, page: null });
  };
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
  return (
    <form className="stats-filters" onSubmit={event => event.preventDefault()}>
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
                onValueChange={value => onChange({ [key]: value, page: null })}
                placeholder="Все"
                options={optionValues(key, param, data, current(key, param)).map(value => ({
                  value,
                  label: optionLabel(key, value),
                  description: optionHints(key, data)[value],
                }))}
              />
            ) : (
              typed(key, param, id)
            )}
            {key === 'q' && <small>Enter — найти</small>}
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
  );
}
