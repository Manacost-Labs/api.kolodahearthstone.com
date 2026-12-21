import { isArtField, showsRenders } from './card-artwork.ts';
import { plainCardText } from './card-text.ts';
import { formatValue, inferKind } from './format.ts';
import type { Row } from './types.ts';

export type HistoryVersion = {
  version_id: number;
  observed_at: string;
  event: string;
  snapshot: Row;
  media?: Record<
    string,
    {
      status: string;
      reason?: string | null;
      archive_url?: string | null;
      sha256?: string | null;
      evidence?: string | null;
      captured_at: string;
    }
  >;
};
export type CardHistoryData = {
  entity: string;
  card_id: string;
  versions: HistoryVersion[];
  coverage?: { first_observed_at?: string | null };
  pagination: { page: number; total: number; total_pages: number };
};

export function archivedHistoryImage(version: HistoryVersion, entity?: string) {
  // The source image of the version comes first: its archive is what the card looked like when it
  // was observed. `local_*` is our own mirror; at the moment of a change it still points to the old
  // file, so it is only a fallback.
  const priorities = [
    'image_url',
    'card_image',
    'card_image_url',
    'framed_image',
    'hero_image_url',
    'local_image_url',
  ];
  const media = Object.entries(version.media || {}).sort(([a], [b]) => {
    const rank = (key: string) => {
      const index = priorities.indexOf(key);
      return index < 0 ? priorities.length : index;
    };
    return rank(a) - rank(b);
  });
  for (const [field, image] of media) {
    if (!showsRenders(entity) && !isArtField(field)) continue;
    const match = image.archive_url?.match(
      /^\/uploads\/card-history-media\/([a-f0-9]{64})\.(png|jpg|webp|gif)$/,
    );
    if (image.status !== 'archived' || !match || image.sha256 !== match[1]) continue;
    return { ...image, field, url: 'https://api.kolodahearthstone.com' + image.archive_url };
  }
  return null;
}
const ignored = new Set([
  'id',
  'created_at',
  'updated_at',
  'first_seen_at',
  'last_seen_at',
  'changed_at',
  'fetched_at',
  'wiki_fetched_at',
  'source_payload',
  'source_payload_json',
  'last_checked_at',
  'last_error',
  'error',
  'import_run_id',
]);
// Sort object keys recursively: transport key order is not a card change.
function canonical(value: unknown): string {
  if (Array.isArray(value)) return '[' + value.map(canonical).join(',') + ']';
  if (value !== null && typeof value === 'object')
    return (
      '{' +
      Object.entries(value)
        .sort(([a], [b]) => a.localeCompare(b))
        .map(([key, entry]) => JSON.stringify(key) + ':' + canonical(entry))
        .join(',') +
      '}'
    );
  return JSON.stringify(value) ?? 'undefined';
}
// Fields that change when our own mirror or the importer moves, not when the card changes.
const serviceFields = new Set(['source_hash']);
export function isServiceField(key: string) {
  return key.startsWith('local_') || serviceFields.has(key);
}
export function historyChanges(before: Row, after: Row, includeService = false) {
  return [...new Set([...Object.keys(before), ...Object.keys(after)])]
    .filter(
      key =>
        !ignored.has(key) &&
        (includeService || !isServiceField(key)) &&
        canonical(before[key]) !== canonical(after[key]),
    )
    .sort()
    .map(key => ({ key, before: before[key], after: after[key] }));
}
const hasDataChange = (older: HistoryVersion, newer: HistoryVersion) =>
  newer.event !== 'changed' || historyChanges(older.snapshot, newer.snapshot).length > 0;
/**
 * Versions with a real change of card data, newest first. A version without a loaded older
 * neighbour cannot be judged and stays. Versions that differ only in service fields are dropped.
 */
export function dataVersions(versions: HistoryVersion[]) {
  return versions.filter((version, index) => {
    const older = versions[index + 1];
    return !older || hasDataChange(older, version);
  });
}
/** The newest real change and the version before it; null when the loaded versions hold none. */
export function latestDataChange(versions: HistoryVersion[]) {
  const visible = dataVersions(versions);
  for (let index = 0; index < visible.length - 1; index++) {
    if (hasDataChange(visible[index + 1], visible[index]))
      return { after: visible[index].version_id, before: visible[index + 1].version_id };
  }
  return null;
}
export function historyIdentity(row: Row, apiBase?: string) {
  const endpoint = apiBase?.split('/').pop();
  const library = apiBase?.match(/\/libraries\/([^/]+)$/)?.[1];
  const entity = library
    ? 'library_card'
    : (
        {
          cards: 'card',
          heroes: 'hero',
          'hero-skins': 'hero_skin',
          'constructed-cards': 'constructed_card',
          'timewarped-cards': 'timewarped_card',
          'library-cards': 'library_card',
          pets: 'pet',
          coins: 'coin',
          'bartender-skins': 'bartender_skin',
        } as Record<string, string>
      )[endpoint || ''];
  const id = row.card_id ?? row.hero_card_id ?? row.skin_id ?? row.pet_id;
  if (!entity || id === null || id === undefined || id === '') return null;
  if (entity === 'library_card' && !row.library && !library) return null;
  return { entity, cardId: entity === 'library_card' ? (row.library || library) + ':' + id : String(id) };
}
/**
 * Labels of versions in the compare lists: «time · event». Two versions of one minute would read alike, so
 * those get their version number. The label depends on the version itself; `pool` (every loaded version, not
 * the filtered list) is only counted once, so a version missing from any list still reads right.
 */
export function versionLabeler(
  pool: HistoryVersion[],
  formatTime: (value: string) => string,
  eventName: (event: string) => string,
): (version: HistoryVersion) => string {
  const perMinute = new Map<string, number>();
  for (const item of pool) {
    const minute = formatTime(item.observed_at);
    perMinute.set(minute, (perMinute.get(minute) ?? 0) + 1);
  }
  return version => {
    const minute = formatTime(version.observed_at);
    const same = (perMinute.get(minute) ?? 0) > 1;
    return `${minute} · ${eventName(version.event)}${same ? ` · №${version.version_id}` : ''}`;
  };
}

const historyLabels: Record<string, string> = {
  name: 'Название',
  name_ru: 'Название',
  name_en: 'Название (англ.)',
  attack: 'Атака',
  health: 'Здоровье',
  durability: 'Прочность',
  armor: 'Броня',
  mana_cost: 'Стоимость',
  cost: 'Стоимость',
  tavern_tier: 'Уровень таверны',
  card_type: 'Тип карты',
  rarity: 'Редкость',
  card_set: 'Набор',
  creature_type: 'Тип существа',
  minion_type: 'Тип существа',
  spell_school: 'Школа магии',
  artist: 'Художник',
  collectible: 'Коллекционная',
  in_pool: 'В пуле таверны',
  duos_only: 'Только дуэты',
  card_class: 'Класс',
  classes: 'Классы',
  keywords: 'Ключевые слова',
  mechanics: 'Механики',
  dbf_id: 'Код DBF',
  dbf: 'Код DBF',
  card_id: 'ID карты',
  golden_variant: 'Золотая версия',
};
/** A reader-facing Russian name of a snapshot field; `fallback` names fields that are not listed. */
export function historyFieldLabel(key: string, fallback: (key: string) => string) {
  return historyLabels[key] ?? fallback(key);
}

const textKey = /^(text|flavor|description)(_[a-z]{2})?$/;
const imageKey = /(^|_)(image|art|portrait)(_url)?$|^(card|golden|framed|hero)_image(_url)?$/;
const languageNames: Record<string, string> = { ru: '', en: ' (англ.)' };

export type FeedChange =
  | { kind: 'value' | 'text'; key: string; label: string; before: string; after: string }
  | { kind: 'image' | 'appeared' | 'removed'; key: string; label: string };
export type FeedEntry = {
  version: HistoryVersion;
  previous: HistoryVersion | null;
  changes: FeedChange[];
};

/** A value as the reader sees it: no card-text markup, `—` for an empty one. */
export function historyValue(key: string, value: unknown): string {
  if (value === null || value === undefined || value === '') return '—';
  if (Array.isArray(value)) return value.length ? value.map(item => historyValue(key, item)).join(', ') : '—';
  if (typeof value === 'object') return JSON.stringify(value);
  if (typeof value === 'string' && textKey.test(key))
    return plainCardText(value, key.endsWith('_en') ? 'en' : 'ru') || '—';
  // Names of creature types, rarities and the like as the rest of the panel writes them.
  return formatValue(inferKind(key, value), value);
}

function describeChanges(older: HistoryVersion, newer: HistoryVersion, fallback: (key: string) => string) {
  const result: FeedChange[] = [];
  let image = false;
  for (const change of historyChanges(older.snapshot, newer.snapshot)) {
    const { key } = change;
    if (imageKey.test(key)) {
      if (!image) result.push({ kind: 'image', key, label: 'Новая картинка' });
      image = true;
      continue;
    }
    const before = historyValue(key, change.before);
    const after = historyValue(key, change.after);
    if (textKey.test(key)) {
      const [name, language = ''] = key.split('_');
      const noun = name === 'flavor' ? 'Флейвор-текст' : name === 'description' ? 'Описание' : 'Текст';
      // Markup-only edits read the same; they are not a change the reader can see.
      if (before !== after)
        result.push({
          kind: 'text',
          key,
          label: noun + (languageNames[language] ?? '') + ' изменён',
          before,
          after,
        });
      continue;
    }
    result.push({ kind: 'value', key, label: historyFieldLabel(key, fallback), before, after });
  }
  // Stats first, then the rest, then the text and the picture: the order a reader scans a card.
  const order = Object.keys(historyLabels);
  const rank = (change: FeedChange) =>
    change.kind === 'image'
      ? 3000
      : change.kind === 'text'
        ? 2000
        : order.indexOf(change.key) < 0
          ? 1000
          : order.indexOf(change.key);
  return result.sort((a, b) => rank(a) - rank(b));
}

/**
 * The change feed, newest first: every version with a real change of card data and what changed.
 * The oldest loaded version has no older neighbour to compare with and stays out until the next
 * page arrives (or forever, when it is the first record). Service-only versions are dropped.
 */
export function historyFeed(versions: HistoryVersion[], fallback: (key: string) => string = key => key) {
  const entries: FeedEntry[] = [];
  for (const [index, version] of versions.entries()) {
    const previous = versions[index + 1] ?? null;
    let changes: FeedChange[] = [];
    if (version.event === 'removed')
      changes = [{ kind: 'removed', key: 'removed', label: 'Удалена из каталога' }];
    else if (version.event === 'new')
      changes = [{ kind: 'appeared', key: 'new', label: 'Карта появилась в каталоге' }];
    else if (previous && version.event !== 'baseline') changes = describeChanges(previous, version, fallback);
    if (changes.length) entries.push({ version, previous, changes });
  }
  return entries;
}
