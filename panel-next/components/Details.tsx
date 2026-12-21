'use client';
import { useEffect, useRef, useState } from 'react';
import Link from 'next/link';
import { Modal } from './Modal';
import { Drawer } from './varylo-ui/feedback/Drawer';
import './RecordDrawer.css';
import { isArtField, showsRenders } from '@/lib/card-artwork';
import { fieldLabel, inferKind } from '@/lib/format';
import { imagesFrom, record, text } from '@/lib/model';
import type { Row } from '@/lib/types';
import { Artwork } from './Artwork';
import { Value } from './ui';
import { CardHistoryFamily } from './CardHistory';
import { historyIdentity } from '@/lib/card-history';
import { type FieldView, readableFields } from '@/lib/card-detail';
const isVideo = (url: string) => /\.(mp4|webm)(\?|$)/i.test(url);

/** The change history of one record, without the surrounding data tabs. */
export function RecordHistory({ row, apiBase }: { row: Row; apiBase?: string }) {
  const identity = historyIdentity(row, apiBase);
  if (!identity) return <p className="empty">Для этой записи история не ведётся.</p>;
  const golden = record(row.golden_variant);
  return (
    <CardHistoryFamily
      goldenId={identity.entity === 'card' && golden.card_id ? String(golden.card_id) : undefined}
      key={identity.entity + ':' + identity.cardId}
      {...identity}
    />
  );
}

export function RecordTabs({
  row,
  cardType,
  apiBase,
  initialTab = 'data',
  withHistory = true,
  cardFields = false,
}: {
  row: Row;
  /** The catalogue section: a card shows its arts, and its renders stay plain links. */
  cardType?: string;
  apiBase?: string;
  initialTab?: string;
  /** False where the change history already has its own place (the card inspector). */
  withHistory?: boolean;
  /** A card record: readable «Все поля» (Russian values, no tags, service columns left to «JSON API»). */
  cardFields?: boolean;
}) {
  const [tab, setTab] = useState(initialTab);
  const [preview, setPreview] = useState<{ label: string; url: string } | null>(null);
  const images = imagesFrom(row, cardType);
  const kindOf = (key: string) =>
    !showsRenders(cardType) && inferKind(key) === 'image' && !isArtField(key) ? 'link' : undefined;
  const fields: FieldView[] = cardFields
    ? readableFields(row)
    : Object.entries(row).map(([key, value]) => ({ key, label: fieldLabel(key), value }));
  const identity = withHistory ? historyIdentity(row, apiBase) : null;
  const tabs = [
    ['data', cardFields ? 'Все поля' : 'Данные'],
    ['images', `Изображения · ${images.length}`],
    ['json', 'JSON API'],
    ...(identity ? [['history', 'История']] : []),
  ];
  const golden = record(row.golden_variant);
  const ids = [row.card_id || row.hero_card_id || row.skin_id || row.pet_id || row.id, golden.card_id].filter(
    v => v !== null && v !== undefined && v !== '',
  );
  const dbfs = [row.dbf, golden.dbf].filter(v => v !== null && v !== undefined && v !== '');
  return (
    <>
      <div className="tabs" role="tablist" aria-label="Детали записи">
        {tabs.map(([id, name]) => (
          <button
            key={id}
            type="button"
            role="tab"
            id={'detail-tab-' + id}
            aria-controls={'detail-panel-' + id}
            aria-selected={tab === id}
            tabIndex={tab === id ? 0 : -1}
            onClick={() => setTab(id)}
            onKeyDown={e => {
              const keys = tabs.map(([key]) => key);
              const i = keys.indexOf(id);
              const delta = e.key === 'ArrowRight' ? 1 : e.key === 'ArrowLeft' ? -1 : 0;
              if (delta) {
                e.preventDefault();
                const next = keys[(i + delta + keys.length) % keys.length];
                setTab(next);
                document.getElementById('detail-tab-' + next)?.focus();
              }
            }}
          >
            {name}
          </button>
        ))}
      </div>
      <section
        role="tabpanel"
        id="detail-panel-data"
        aria-labelledby="detail-tab-data"
        hidden={tab !== 'data'}
      >
        <dl className="facts">
          {fields.map(field => (
            <div key={field.key}>
              <dt>{field.label}</dt>
              <dd>
                {field.text === undefined ? (
                  <Value value={field.value} name={field.key} kind={kindOf(field.key)} row={row} />
                ) : field.text ? (
                  <span className="field-text">{field.text}</span>
                ) : (
                  <span className="value-empty">—</span>
                )}
              </dd>
            </div>
          ))}
        </dl>
        {cardFields && (
          <p className="facts-note">Служебные поля и вложенные данные — во вкладке «JSON API».</p>
        )}
      </section>
      <section
        role="tabpanel"
        id="detail-panel-images"
        aria-labelledby="detail-tab-images"
        hidden={tab !== 'images'}
      >
        {images.length ? (
          <div className="image-grid">
            {images.map(image => (
              <button key={image.url} type="button" onClick={() => setPreview(image)}>
                {isVideo(image.url) ? (
                  // A clip is not fetched while the tab is hidden, and never before the reader opens it.
                  <video
                    src={tab === 'images' ? image.url : undefined}
                    preload="none"
                    muted
                    aria-label={image.label}
                  />
                ) : (
                  <Artwork urls={[image.url]} />
                )}
                <span>{image.label}</span>
              </button>
            ))}
          </div>
        ) : (
          <p className="empty">Изображения отсутствуют</p>
        )}
      </section>
      <section
        role="tabpanel"
        id="detail-panel-json"
        aria-labelledby="detail-tab-json"
        hidden={tab !== 'json'}
      >
        <div className="api-links">
          {(apiBase ? ids : []).map(id => (
            <a
              key={String(id)}
              href={apiBase + '/' + encodeURIComponent(String(id))}
              target="_blank"
              rel="noopener noreferrer"
            >
              <code>
                {apiBase}/{String(id)}
              </code>
            </a>
          ))}
          {(apiBase ? dbfs : []).map(dbf => (
            <a
              key={'dbf-' + String(dbf)}
              href={apiBase + '/by-dbf/' + encodeURIComponent(String(dbf))}
              target="_blank"
              rel="noopener noreferrer"
            >
              <code>
                {apiBase}/by-dbf/{String(dbf)}
              </code>
            </a>
          ))}
        </div>
        <pre>{JSON.stringify(row, null, 2)}</pre>
      </section>
      {identity && (
        <section
          role="tabpanel"
          id="detail-panel-history"
          aria-labelledby="detail-tab-history"
          hidden={tab !== 'history'}
        >
          {tab === 'history' && (
            <CardHistoryFamily
              goldenId={identity.entity === 'card' && golden.card_id ? String(golden.card_id) : undefined}
              key={identity.entity + ':' + identity.cardId}
              {...identity}
            />
          )}
        </section>
      )}
      {preview && (
        // Escape closes only the preview: the drawer below listens on the document and must not see it.
        // biome-ignore lint/a11y/noStaticElementInteractions: keyboard events are only intercepted, nothing is activated
        <div onKeyDown={event => event.key === 'Escape' && event.stopPropagation()}>
          <Modal title={preview.label} onClose={() => setPreview(null)}>
            {isVideo(preview.url) ? (
              <video
                className="image-full"
                controls
                muted
                preload="metadata"
                src={preview.url}
                aria-label={preview.label}
              />
            ) : (
              <img className="image-full" src={preview.url} alt={preview.label} />
            )}
          </Modal>
        </div>
      )}
    </>
  );
}

export function RecordDetails({
  row,
  title,
  onClose,
  editable = false,
  apiBase,
}: {
  row: Row;
  title: string;
  onClose: () => void;
  editable?: boolean;
  apiBase?: string;
}) {
  const [open, setOpen] = useState(true);
  const timer = useRef<ReturnType<typeof setTimeout> | null>(null);
  // The element that opened the panel (a row button): focus goes back to it when the panel is gone.
  const opener = useRef<Element | null>(typeof document === 'undefined' ? null : document.activeElement);
  useEffect(
    () => () => {
      if (timer.current) clearTimeout(timer.current);
    },
    [],
  );
  // Let the slide-out finish before the parent drops the record; focus goes back to the opener as the drawer closes.
  const close = () => {
    setOpen(false);
    if (!timer.current)
      timer.current = setTimeout(() => {
        // The drawer restores focus itself, but a mouse click on the × can leave it on <body>.
        if (opener.current instanceof HTMLElement && opener.current.isConnected) opener.current.focus();
        onClose();
      }, 300);
  };
  return (
    <Drawer
      open={open}
      onOpenChange={next => !next && close()}
      size="lg"
      title={title}
      closeLabel="Закрыть"
      className="record-drawer"
      layerClassName="record-drawer-layer"
      footer={
        <div className="modal-actions">
          {editable && (
            <Link
              className="button"
              prefetch={false}
              href={'/?action=edit&id=' + encodeURIComponent(text(row.id))}
            >
              Редактировать
            </Link>
          )}
          <Link
            className="button secondary"
            prefetch={false}
            href={
              '/?action=analytics&stats=card&q=' +
              encodeURIComponent(text(row.name_en || row.name || row.name_ru, ''))
            }
          >
            Статистика
          </Link>
        </div>
      }
    >
      <RecordTabs row={row} apiBase={apiBase} />
    </Drawer>
  );
}
