'use client';
import { useEffect, useId, useMemo, useRef } from 'react';
import Link from 'next/link';
import { useSearchParams } from 'next/navigation';
import { ArrowSquareOutIcon } from '@phosphor-icons/react/dist/ssr/ArrowSquareOut';
import { CaretLeftIcon } from '@phosphor-icons/react/dist/ssr/CaretLeft';
import { CaretRightIcon } from '@phosphor-icons/react/dist/ssr/CaretRight';
import { ChartBarIcon } from '@phosphor-icons/react/dist/ssr/ChartBar';
import { PencilSimpleIcon } from '@phosphor-icons/react/dist/ssr/PencilSimple';
import { cardDetail } from '@/lib/card-detail';
import { artRow, showsRenders } from '@/lib/card-artwork';
import { cardMedia } from '@/lib/card-media';
import { fallbackNote, missingNote, shownLang, type CardLang } from '@/lib/card-locale';
import { parseCardText } from '@/lib/card-text';
import { text } from '@/lib/model';
import './inspector.css';
import type { Row } from '@/lib/types';
import { CardMedia } from './CardMedia';
import { CopyButton } from './CopyButton';
import { RecordHistory, RecordTabs } from './Details';
import { LocaleSwitch } from './LocaleSwitch';
import { Modal } from './Modal';
import { useCardLang, useRowLocales } from './useCardLocale';
import { StatusBadge, Time } from './ui';
import { Tabs } from './varylo-ui/navigation/Tabs';

type Props = {
  row: Row;
  cardType: string;
  tribes: Record<string, string>;
  apiBase: string;
  editable: boolean;
  position?: string;
  onPrev?: () => void;
  onNext?: () => void;
  onClose: () => void;
};

// Card text as React elements: tags never reach the DOM as markup.
function CardText({ value, lang }: { value: string; lang: CardLang }) {
  const nodes: React.ReactNode[] = [];
  let offset = 0; // the position in the text is a stable key
  for (const token of parseCardText(value, lang)) {
    if (token.kind === 'break') nodes.push(<br key={offset} />);
    else {
      let node: React.ReactNode = token.text;
      if (token.italic) node = <i>{node}</i>;
      if (token.bold) node = <strong>{node}</strong>;
      nodes.push(<span key={offset}>{node}</span>);
      offset += token.text.length;
    }
    offset += 1;
  }
  return nodes;
}

function Group({
  title,
  className,
  children,
}: {
  title: string;
  className?: string;
  children: React.ReactNode;
}) {
  const id = useId();
  return (
    <section className={['inspector-group', className].filter(Boolean).join(' ')} aria-labelledby={id}>
      <h3 id={id} className="inspector-group__title">
        {title}
      </h3>
      {children}
    </section>
  );
}

export function CardInspector({
  row,
  cardType,
  tribes,
  apiBase,
  editable,
  position,
  onPrev,
  onNext,
  onClose,
}: Props) {
  // The tab lives in the address (`&tab=history`) so a card's history can be linked; an unknown value means
  // the card. Switching rewrites the entry (replaceState), so Back closes the window instead of paging tabs.
  const section: 'card' | 'history' = useSearchParams().get('tab') === 'history' ? 'history' : 'card';
  const frame = useRef<HTMLDivElement>(null);
  const setSection = (value: 'card' | 'history') => {
    const next = new URLSearchParams(window.location.search);
    if (value === 'history') next.set('tab', 'history');
    else next.delete('tab');
    window.history.replaceState(null, '', window.location.pathname + (next.size ? `?${next}` : ''));
    // The new tab starts from its top, not from where the other one was scrolled.
    frame.current?.closest('dialog')?.scrollTo({ top: 0 });
  };
  const detail = cardDetail(row, cardType, tribes);
  const { lang, setLang } = useCardLang();
  const rows = useMemo(() => [row], [row]);
  const locales = useRowLocales(rows, lang);
  const entry = locales.of(row);
  const translated = entry.state === 'ok' ? entry : null;
  const shown = shownLang(lang, entry) ?? lang;
  const title = translated ? translated.value.name : detail.name;
  // A card shows its arts; for a hero, skin, pet or coin the render in the chosen language leads the gallery.
  const media = useMemo(
    () =>
      cardMedia(
        artRow(row, cardType),
        showsRenders(cardType) && translated?.value.renderUrl
          ? { url: translated.value.renderUrl, lang: shown }
          : null,
      ),
    [row, cardType, translated, shown],
  );
  const subtitle = translated ? { value: detail.name, lang: 'ru' } : { value: detail.nameEn, lang: 'en' };
  const mainText = translated
    ? { value: translated.value.text, lang: shown }
    : { value: detail.text.ru, lang: 'ru' as CardLang };
  const secondText = translated
    ? { value: detail.text.ru, lang: 'ru' as CardLang }
    : { value: detail.text.en, lang: 'en' as CardLang };
  const flavor = translated ? translated.value.flavor : detail.text.flavor;
  const note = translated?.value.fallback
    ? fallbackNote(lang)
    : entry.state === 'missing'
      ? missingNote
      : null;
  const apiId = detail.ids.find(id => id.key === 'card_id')?.value;

  // `tab` belongs to an open card: once the window is gone it must not open the next card on its history.
  useEffect(
    () => () => {
      const next = new URLSearchParams(window.location.search);
      if (next.has('card') || !next.has('tab')) return;
      next.delete('tab');
      window.history.replaceState(null, '', window.location.pathname + (next.size ? `?${next}` : ''));
    },
    [],
  );

  useEffect(() => {
    const step = (event: KeyboardEvent) => {
      if (event.defaultPrevented || event.altKey || event.ctrlKey || event.metaKey) return;
      // An image preview opened from the tabs sits on top; arrows belong to it, not to the card list.
      if (document.querySelectorAll('dialog[open]').length > 1) return;
      const target = event.target;
      if (
        target instanceof HTMLElement &&
        target.closest('input,textarea,select,[role="tab"],[role="radio"],[role="combobox"]')
      )
        return;
      if (event.key === 'ArrowLeft' && onPrev) onPrev();
      if (event.key === 'ArrowRight' && onNext) onNext();
    };
    window.addEventListener('keydown', step);
    return () => window.removeEventListener('keydown', step);
  }, [onPrev, onNext]);

  return (
    <Modal title={title} onClose={onClose} wide>
      <div ref={frame} className="inspector-window">
        <Tabs
          className="inspector-mode"
          label="Раздел карточки"
          value={section}
          onValueChange={value => setSection(value === 'history' ? 'history' : 'card')}
          items={[
            { value: 'card', label: 'Карточка' },
            { value: 'history', label: 'История изменений' },
          ]}
        />
        {section === 'card' ? (
          <>
            <div className="inspector-locale">
              <LocaleSwitch lang={lang} onChange={setLang} />
              {note && (
                <p className="inspector-locale-note" lang="ru">
                  {note}
                </p>
              )}
              {entry.state === 'error' && (
                <p className="inspector-locale-note" lang="ru">
                  Не удалось загрузить перевод — показаны данные панели{' '}
                  <button type="button" className="link-button" onClick={locales.retry}>
                    Повторить
                  </button>
                </p>
              )}
            </div>
            <div className="inspector">
              <div className="inspector-media">
                <CardMedia items={media} title={title} />
              </div>
              <div className="inspector-body">
                {subtitle.value && subtitle.value !== title && (
                  <p className="inspector-subtitle" lang={subtitle.lang}>
                    {subtitle.value}
                  </p>
                )}
                {detail.main.length > 0 && (
                  <Group title="Основное" className="inspector-main">
                    <dl className="inspector-facts">
                      {detail.main.map(item => (
                        <div key={item.key} data-fact={item.key}>
                          <dt>{item.label}</dt>
                          <dd>
                            {item.tone && item.tone !== 'neutral' ? (
                              <StatusBadge label={item.value} tone={item.tone} />
                            ) : (
                              item.value
                            )}
                          </dd>
                        </div>
                      ))}
                    </dl>
                  </Group>
                )}
                {detail.stats.length > 0 && (
                  <Group title="Параметры">
                    <dl className="inspector-stats">
                      {detail.stats.map(stat => (
                        <div key={stat.key} data-stat={stat.key}>
                          <dt>{stat.label}</dt>
                          <dd>{stat.value}</dd>
                        </div>
                      ))}
                    </dl>
                  </Group>
                )}
                {(mainText.value || detail.mechanics.length > 0 || secondText.value || flavor) && (
                  <Group title="Текст">
                    <div className="inspector-text">
                      {mainText.value && (
                        <p lang={mainText.lang}>
                          <CardText value={mainText.value} lang={mainText.lang} />
                        </p>
                      )}
                      {detail.mechanics.length > 0 && (
                        <ul className="mechanics" aria-label="Механики">
                          {detail.mechanics.map(mechanic => (
                            <li key={mechanic}>{mechanic}</li>
                          ))}
                        </ul>
                      )}
                      {secondText.value && (
                        <p className="inspector-text__en" lang={secondText.lang}>
                          <CardText value={secondText.value} lang={secondText.lang} />
                        </p>
                      )}
                      {flavor && (
                        <p className="inspector-flavor" lang={translated ? shown : 'ru'}>
                          <CardText value={flavor} lang={translated ? shown : 'ru'} />
                        </p>
                      )}
                    </div>
                  </Group>
                )}
                {detail.ids.length > 0 && (
                  <Group title="Идентификаторы">
                    <dl className="inspector-ids">
                      {detail.ids.map(id => (
                        <div key={id.key} data-id={id.key}>
                          <dt>{id.label}</dt>
                          <dd>
                            <code>{id.value}</code>
                            {id.copy && <CopyButton value={id.value} label={id.label} />}
                          </dd>
                        </div>
                      ))}
                    </dl>
                  </Group>
                )}
                {(Boolean(detail.updatedAt) || detail.artist || detail.wikiUrl) && (
                  <Group title="Ещё">
                    <p className="inspector-meta">
                      {Boolean(detail.updatedAt) && (
                        <span>
                          Обновлено <Time value={detail.updatedAt} relative />
                        </span>
                      )}
                      {detail.artist && <span>Художник: {detail.artist}</span>}
                      {detail.wikiUrl && (
                        <a href={detail.wikiUrl} target="_blank" rel="noopener noreferrer">
                          Wiki <ArrowSquareOutIcon size={13} aria-hidden="true" />
                        </a>
                      )}
                    </p>
                  </Group>
                )}
              </div>
            </div>
            <section className="inspector-more" aria-label="Все поля, изображения и JSON API">
              <RecordTabs row={row} cardType={cardType} apiBase={apiBase} withHistory={false} cardFields />
            </section>
            <footer className="inspector-footer">
              {(onPrev || onNext) && (
                <div className="inspector-nav">
                  <button
                    type="button"
                    className="icon-button"
                    onClick={onPrev}
                    disabled={!onPrev}
                    aria-label="Предыдущая запись"
                  >
                    <CaretLeftIcon size={18} aria-hidden="true" />
                  </button>
                  {position && <span>{position}</span>}
                  <button
                    type="button"
                    className="icon-button"
                    onClick={onNext}
                    disabled={!onNext}
                    aria-label="Следующая запись"
                  >
                    <CaretRightIcon size={18} aria-hidden="true" />
                  </button>
                </div>
              )}
              <div className="modal-actions">
                {apiId && (
                  <a
                    className="button secondary"
                    href={`${apiBase}/${encodeURIComponent(apiId)}`}
                    target="_blank"
                    rel="noopener noreferrer"
                  >
                    <ArrowSquareOutIcon size={16} aria-hidden="true" /> API
                  </a>
                )}
                <Link
                  className="button secondary"
                  prefetch={false}
                  href={`/?action=analytics&stats=card&q=${encodeURIComponent(text(row.name_en || row.name || row.name_ru, ''))}`}
                >
                  <ChartBarIcon size={16} aria-hidden="true" /> Статистика
                </Link>
                {editable && (
                  <Link
                    className="button"
                    prefetch={false}
                    href={`/?action=edit&id=${encodeURIComponent(text(row.id))}`}
                  >
                    <PencilSimpleIcon size={16} aria-hidden="true" /> Редактировать
                  </Link>
                )}
              </div>
            </footer>
          </>
        ) : (
          <RecordHistory key={String(row.card_id)} row={row} apiBase={apiBase} />
        )}
      </div>
    </Modal>
  );
}
