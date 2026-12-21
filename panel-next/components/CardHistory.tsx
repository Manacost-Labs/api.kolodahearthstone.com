'use client';
import { useEffect, useState } from 'react';
import {
  archivedHistoryImage,
  type CardHistoryData,
  type HistoryVersion,
  dataVersions,
  historyChanges,
  historyFeed,
  latestDataChange,
  versionLabeler,
} from '@/lib/card-history';
import { isArtField, showsRenders } from '@/lib/card-artwork';
import { fieldLabel, formatLocalDateTime, inferKind } from '@/lib/format';
import { Time, Value } from './ui';
import { HistoryImage } from './HistoryImage';
import './card-history.css';

const eventNames: Record<string, string> = {
  baseline: 'Начальный снимок',
  new: 'Добавлена',
  changed: 'Изменена',
  removed: 'Удалена из каталога',
  renamed: 'Изменён идентификатор',
};
export function CardHistory({
  entity,
  cardId,
  compare,
  onCompareChange,
}: {
  entity: string;
  cardId: string;
  // Owned by the parent so that the open comparison survives a switch of the card variant.
  compare: boolean;
  onCompareChange: (open: boolean) => void;
}) {
  const [legacy, setLegacy] = useState(false);
  const [data, setData] = useState<CardHistoryData | null>(null);
  const [request, setRequest] = useState({ page: 1 });
  const page = request.page;
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  // Only the data changes are interesting by default; service-only versions are hidden.
  const [dataOnly, setDataOnly] = useState(true);
  // The reader's own choice; until then the newest real change (or the two newest versions) is shown.
  const [chosen, setChosen] = useState<{ before: number; after: number } | null>(null);
  useEffect(() => {
    const page = request.page;
    const controller = new AbortController();
    const query = new URLSearchParams({
      action: 'card_history',
      entity,
      card_id: cardId,
      page: String(page),
      legacy: legacy ? '1' : '0',
    });
    setBusy(true);
    setError('');
    void fetch((process.env.NEXT_PUBLIC_PANEL_BASE_PATH || '') + '/api/panel?' + query, {
      signal: controller.signal,
      cache: 'no-store',
    })
      .then(async response => {
        const payload = await response.json();
        if (!response.ok || !payload.ok) throw new Error(payload.message || 'Не удалось загрузить историю.');
        if (controller.signal.aborted) return;
        const incoming: CardHistoryData = payload.data;
        setData(previous =>
          page === 1 || !previous
            ? incoming
            : {
                ...incoming,
                versions: [...previous.versions, ...incoming.versions].filter(
                  (version, index, all) =>
                    all.findIndex(item => item.version_id === version.version_id) === index,
                ),
              },
        );
        if (page === 1) setChosen(null);
      })
      .catch(cause => {
        if (!controller.signal.aborted) setError(cause instanceof Error ? cause.message : 'Ошибка загрузки.');
      })
      .finally(() => {
        if (!controller.signal.aborted) setBusy(false);
      });
    return () => controller.abort();
  }, [entity, cardId, legacy, request]);
  const loaded = data?.versions || [];
  const versions = dataOnly ? dataVersions(loaded) : loaded;
  const defaults = dataOnly
    ? latestDataChange(loaded)
    : loaded.length > 1
      ? { after: loaded[0].version_id, before: loaded[1].version_id }
      : null;
  const { before, after } = chosen ?? defaults ?? { before: 0, after: 0 };
  const hasMore = !!data && page < data.pagination.total_pages;
  const noDataChange = dataOnly && !chosen && !defaults && loaded.length > 1;
  const oldVersion = loaded.find(version => version.version_id === before);
  const newVersion = loaded.find(version => version.version_id === after);
  const changes =
    oldVersion && newVersion ? historyChanges(oldVersion.snapshot, newVersion.snapshot, !dataOnly) : [];
  const feed = historyFeed(loaded, fieldLabel);
  // Card renders are not drawn: a card gets «До / После» only when its archived art differs between the versions.
  const comparable = (older: HistoryVersion, newer: HistoryVersion) =>
    showsRenders(entity) ||
    archivedHistoryImage(older, entity)?.url !== archivedHistoryImage(newer, entity)?.url;
  const kindOf = (key: string) =>
    !showsRenders(entity) && inferKind(key) === 'image' && !isArtField(key) ? 'link' : undefined;
  const startedAt = data?.coverage?.first_observed_at || loaded[loaded.length - 1]?.observed_at || '';
  const singleVersion = !!data && !hasMore && loaded.length === 1;
  const showMore = (
    <button
      type="button"
      className="button secondary"
      disabled={busy || !!error}
      onClick={() => setRequest(value => ({ page: value.page + 1 }))}
    >
      Показать ещё
    </button>
  );
  const versionLabel = versionLabeler(
    loaded,
    value => formatLocalDateTime(value),
    event => eventNames[event] || event,
  );
  const select = (label: string, value: number, update: (value: number) => void) => (
    <label>
      <span>{label}</span>
      <select value={value} onChange={event => update(Number(event.target.value))}>
        <option value={0}>Выберите версию</option>
        {versions.map(version => (
          <option key={version.version_id} value={version.version_id}>
            {versionLabel(version)}
          </option>
        ))}
      </select>
    </label>
  );
  return (
    <div className="card-history">
      {loaded.length > 0 && (
        <p className="muted">
          Сохраняем наблюдённые изменения. Даты показывают момент записи, а не дату выхода патча. До начала
          записи история может быть неполной. Архивные изображения показываются с датой захвата; старые ссылки
          могут измениться у источника.
        </p>
      )}
      {entity === 'card' && (
        <label className="history-source">
          <span>Источник истории</span>
          <select
            value={legacy ? 'legacy' : 'catalog'}
            onChange={event => {
              setData(null);
              setRequest({ page: 1 });
              setLegacy(event.target.value === 'legacy');
            }}
          >
            <option value="catalog">Снимки каталога</option>
            <option value="legacy">Старый журнал Полей сражений</option>
          </select>
        </label>
      )}
      {error && (
        <div role="alert" className="notice bad">
          {error}{' '}
          <button type="button" onClick={() => setRequest(value => ({ ...value }))}>
            Повторить
          </button>
        </div>
      )}
      {busy && <p role="status">Загружаем версии…</p>}
      {data && loaded.length > 0 && <p role="status">Сохранено версий: {data.pagination.total}</p>}
      {!busy && !error && data && !loaded.length && (
        <p className="empty">Для этой карты ещё нет сохранённых версий.</p>
      )}
      {singleVersion && (
        <p role="status" className="history-none">
          Первая запись — <Time value={startedAt} />, изменений с тех пор не было.
        </p>
      )}
      {loaded.length > 1 && (
        <section className="history-feed" aria-label="Лента изменений">
          <ul>
            {feed.map(entry => (
              <li key={entry.version.version_id} className="history-entry">
                <p className="history-entry__when">
                  <Time value={entry.version.observed_at} />
                </p>
                <ul className="history-changes">
                  {entry.changes.map(change => (
                    <li key={change.key} data-kind={change.kind}>
                      <strong>{change.label}</strong>
                      {(change.kind === 'value' || change.kind === 'text') && (
                        <span className="history-delta">
                          <del>{change.before}</del>
                          <span aria-hidden="true"> → </span>
                          <span className="sr-only"> стало </span>
                          <ins>{change.after}</ins>
                        </span>
                      )}
                    </li>
                  ))}
                </ul>
                {entry.previous &&
                  entry.changes.some(change => change.kind === 'image') &&
                  comparable(entry.previous, entry.version) && (
                    <div className="history-image-comparison">
                      <HistoryImage entity={entity} version={entry.previous} label="До" />
                      <HistoryImage entity={entity} version={entry.version} label="После" />
                    </div>
                  )}
              </li>
            ))}
          </ul>
          {!feed.length && !busy && !error && !hasMore && (
            <p role="status" className="history-none">
              Изменений данных карты не найдено. Записываем с <Time value={startedAt} />.
            </p>
          )}
          {!feed.length && !busy && !error && hasMore && (
            <p role="status" className="history-none">
              На загруженных страницах изменений данных карты нет.
            </p>
          )}
          {hasMore && showMore}
        </section>
      )}
      {loaded.length > 1 && (
        <button
          type="button"
          className="button secondary history-compare-toggle"
          aria-expanded={compare}
          onClick={() => onCompareChange(!compare)}
        >
          {compare ? 'Скрыть сравнение' : 'Сравнить версии'}
        </button>
      )}
      {compare && versions.length > 0 && (
        <>
          <label className="history-filter">
            <input
              type="checkbox"
              checked={dataOnly}
              onChange={event => {
                setDataOnly(event.target.checked);
                setChosen(null);
              }}
            />
            <span>Только изменения данных</span>
          </label>
          {noDataChange && (
            <div role="status" className="notice history-no-change">
              <p>На загруженных страницах менялись только служебные поля, изменений данных карты нет.</p>
              {hasMore ? (
                showMore
              ) : (
                <button type="button" className="button secondary" onClick={() => setDataOnly(false)}>
                  Показать все версии
                </button>
              )}
            </div>
          )}
          <div className="history-comparison-controls">
            {select('До', before, value => setChosen({ before: value, after }))}
            {select('После', after, value => setChosen({ before, after: value }))}
          </div>
          {oldVersion && newVersion && (
            <section aria-label="Различия версий">
              {comparable(oldVersion, newVersion) && (
                <div className="history-image-comparison">
                  <HistoryImage entity={entity} version={oldVersion} label="До" />
                  <HistoryImage entity={entity} version={newVersion} label="После" />
                </div>
              )}
              <p>
                {versionLabel(oldVersion)} → {versionLabel(newVersion)}
              </p>
              {newVersion.event === 'removed' && (
                <p className="notice">Карта удалена из каталога; её последний снимок сохранён.</p>
              )}
              {changes.length ? (
                <div className="table-scroll">
                  <table className="history-diff">
                    <thead>
                      <tr>
                        <th>Поле</th>
                        <th>До</th>
                        <th>После</th>
                      </tr>
                    </thead>
                    <tbody>
                      {changes.map(change => (
                        <tr key={change.key}>
                          <th scope="row">{fieldLabel(change.key)}</th>
                          <td>
                            <Value value={change.before} name={change.key} kind={kindOf(change.key)} />
                          </td>
                          <td>
                            <Value value={change.after} name={change.key} kind={kindOf(change.key)} />
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              ) : (
                <p>Характеристики и текст совпадают.</p>
              )}
            </section>
          )}
          <ol className="history-timeline">
            {versions.map(version => (
              <li key={version.version_id}>
                <span>{versionLabel(version)}</span>
                <button
                  type="button"
                  className="button secondary"
                  onClick={() => {
                    setChosen({
                      after: version.version_id,
                      before: versions[versions.indexOf(version) + 1]?.version_id || 0,
                    });
                  }}
                >
                  Сравнить с предыдущей
                </button>
                <details>
                  <summary>Полный снимок</summary>
                  <pre>{JSON.stringify(version.snapshot, null, 2)}</pre>
                </details>
              </li>
            ))}
          </ol>
        </>
      )}
    </div>
  );
}

export function CardHistoryFamily({
  entity,
  cardId,
  goldenId,
}: {
  entity: string;
  cardId: string;
  goldenId?: string;
}) {
  const [variant, setVariant] = useState(cardId);
  const [compare, setCompare] = useState(false);
  return (
    <>
      {goldenId && (
        <label className="history-source">
          <span>Версия карты</span>
          <select value={variant} onChange={event => setVariant(event.target.value)}>
            <option value={cardId}>Обычная</option>
            <option value={goldenId}>Золотая</option>
          </select>
        </label>
      )}
      <CardHistory
        key={variant}
        entity={entity}
        cardId={variant}
        compare={compare}
        onCompareChange={setCompare}
      />
    </>
  );
}
