// Curated view of one catalogue record for the card inspector. Pure, so it is unit-tested.
import { classifyMechanics, setLabel, spellSchoolLabel } from './card-labels.ts';
import { plainCardText } from './card-text.ts';
import {
  cardTypeLabels,
  fieldLabel,
  knownClassLabel,
  knownLabel,
  rarityLabels,
  type Tone,
  tribeLabels,
  yesNo,
} from './format.ts';
import { decode, mediaUrl, record, text } from './model.ts';
import type { Row } from './types.ts';

export type Stat = { key: string; label: string; value: string };
/** One labelled fact of the «Основное» group. */
export type Fact = { key: string; label: string; value: string; tone?: Tone };
/** One line of the «Идентификаторы» group; `copy` is false for a code shown only for reference. */
export type IdFact = { label: string; value: string; copy: boolean };

const present = (value: unknown) => value !== null && value !== undefined && String(value).trim() !== '';

/** Battlegrounds `notes` hold "RU text\nМеханики: A, B\nEN: English text" (scan_cards.php build_notes). */
export function parseBattlegroundNotes(notes: unknown): { ru: string; en: string; mechanics: string[] } {
  const ru: string[] = [];
  let en = '';
  let mechanics: string[] = [];
  for (const line of String(notes ?? '').split(/\r?\n/)) {
    const trimmed = line.trim();
    if (!trimmed) continue;
    if (/^Механики:/u.test(trimmed))
      mechanics = trimmed
        .replace(/^Механики:\s*/u, '')
        .split(',')
        .map(item => item.trim())
        .filter(Boolean);
    else if (/^EN:/.test(trimmed)) en = trimmed.replace(/^EN:\s*/, '');
    else ru.push(trimmed);
  }
  return { ru: ru.join('\n'), en, mechanics };
}

function stringList(value: unknown): string[] {
  const decoded = decode(value);
  if (!Array.isArray(decoded)) return [];
  return decoded
    .map(item => (typeof item === 'string' ? item : text(record(item).name || record(item).slug, '')))
    .filter(Boolean);
}

/** Identifier used in `?card=`; stable across reloads for every category. */
export function cardKey(row: Row): string {
  return text(row.card_id || row.hero_card_id || row.variant_id || row.id || row.dbf, '');
}

export function matchesCard(row: Row, key: string): boolean {
  if (!key) return false;
  return [row.card_id, row.hero_card_id, row.variant_id, row.id, row.dbf].some(
    value => present(value) && String(value) === key,
  );
}

/** Link that opens a card in its category, e.g. from the command palette. */
export function cardHref(cardType: string, key: string): string {
  const query = new URLSearchParams();
  if (cardType) query.set('card_type', cardType);
  query.set('card', key);
  return `/?${query}`;
}

const statFields: [string[], string][] = [
  [['tavern_tier', 'tier_value'], 'Уровень'],
  [['level'], 'Уровень'],
  [['mana_cost', 'cost'], 'Стоимость'],
  [['attack'], 'Атака'],
  [['health'], 'Здоровье'],
  [['armor'], 'Броня'],
  [['durability'], 'Прочность'],
];

const formatNames: Record<string, string> = { standard: 'Стандарт', wild: 'Вольный', twist: 'Твист' };

/** `formats` is a "standard,wild" string in panel rows. */
function formatList(value: unknown): string {
  return String(value ?? '')
    .split(',')
    .map(item => item.trim())
    .filter(Boolean)
    .map(item => formatNames[item.toLowerCase()] ?? item)
    .join(', ');
}

export function cardDetail(row: Row, cardType: string, tribes: Record<string, string>) {
  const golden = record(row.golden_variant);
  const wiki = record(row.wiki);
  const notes = parseBattlegroundNotes(row.notes);
  const battlegrounds = ['', 'minion', 'spell'].includes(cardType);
  const ru = text(row.text_ru || (battlegrounds ? notes.ru : '') || row.hero_description, '');
  const en = text(row.text_en || (battlegrounds ? notes.en : ''), '');
  const keywords = classifyMechanics([
    ...notes.mechanics,
    ...stringList(row.mechanics_json),
    ...stringList(wiki.wiki_mechanics_json),
  ]);
  // Codes the dictionaries do not know: listed for reference under «Идентификаторы», never as a badge.
  const unknown: IdFact[] = [];
  const remember = (label: string, value: unknown) => {
    const raw = text(value, '');
    if (raw) unknown.push({ label, value: raw, copy: false });
  };
  if (keywords.unknown.length) remember('Метки (код)', keywords.unknown.join(', '));

  const stats: Stat[] = [];
  for (const [keys, label] of statFields) {
    const key = keys.find(field => present(row[field]));
    if (key && !stats.some(stat => stat.label === label)) stats.push({ key, label, value: String(row[key]) });
  }

  const main: Fact[] = [];
  const fact = (key: string, label: string, value: string | null, tone?: Tone) => {
    if (value) main.push({ key, label, value, tone });
  };
  const typeSlug = text(row.card_type || cardType || 'minion', '').toLowerCase();
  const typeName = knownLabel(cardTypeLabels, typeSlug);
  fact('type', 'Тип', typeName);
  if (!typeName) remember('Тип (код)', typeSlug);
  const tribe = text(row.creature_type || row.minion_type || row.race, '');
  if (tribe) {
    const tribeName = tribes[tribe] || tribes[tribe.toLowerCase()] || knownLabel(tribeLabels, tribe);
    fact('tribe', 'Тип существа', tribeName || null);
    if (!tribeName) remember('Тип существа (код)', tribe);
  }
  if (present(row.spell_school)) {
    const school = spellSchoolLabel(row.spell_school);
    fact('school', 'Школа заклинаний', school);
    if (!school) remember('Школа заклинаний (код)', row.spell_school);
  }
  if (present(row.class_name_ru || row.class_slug)) {
    const name = present(row.class_name_ru) ? text(row.class_name_ru) : knownClassLabel(row.class_slug);
    fact('class', 'Класс', name);
    if (!name) remember('Класс (код)', row.class_slug);
  }
  if (present(row.rarity_name_ru || row.rarity)) {
    const name = present(row.rarity_name_ru)
      ? text(row.rarity_name_ru)
      : knownLabel(rarityLabels, row.rarity);
    fact('rarity', 'Редкость', name);
    if (!name) remember('Редкость (код)', row.rarity);
  }
  if (present(row.card_set)) {
    const name = setLabel(row.card_set);
    fact('set', 'Набор', name);
    if (!name) remember('Набор (код)', row.card_set);
  }
  if (present(row.formats)) fact('formats', 'Форматы', formatList(row.formats), 'info');
  if (present(row.in_pool))
    fact(
      'pool',
      'В пуле',
      Number(row.in_pool) === 1 ? 'Да' : 'Нет',
      Number(row.in_pool) === 1 ? 'good' : 'neutral',
    );
  if (Number(row.duos_only) === 1) fact('duos', 'Только дуо', 'Да', 'info');

  const ids: IdFact[] = [
    { label: 'Card ID', value: text(row.card_id || row.hero_card_id, ''), copy: true },
    { label: 'DBF', value: text(row.dbf, ''), copy: true },
    { label: 'Золотая · Card ID', value: text(golden.card_id || row.golden_card_id, ''), copy: true },
    { label: 'Золотая · DBF', value: text(golden.dbf || row.golden_dbf, ''), copy: true },
  ].filter(item => item.value);
  ids.push(...unknown);

  const unique = (urls: unknown[]) => [...new Set(urls.map(mediaUrl).filter(Boolean))];
  const images = {
    normal: unique([
      row.card_image,
      row.card_image_url,
      row.image_url,
      row.static_image_url,
      row.hero_image_url,
      row.local_image_url,
      row.art_image,
      row.full_art_url,
    ]),
    golden: unique([
      row.golden_image,
      golden.card_image,
      row.golden_image_url,
      row.image_gold_url,
      golden.art_image,
    ]),
  };

  return {
    name: text(
      row.name_ru || row.name || row.pet_name || row.card_name_ru || row.coin_name_en || row.name_en,
      'Без названия',
    ),
    nameEn: text(row.name_en || row.card_name_en, ''),
    main,
    stats,
    text: { ru, en, flavor: text(row.flavor_ru || row.flavor_text, '') },
    mechanics: keywords.labels,
    ids,
    images,
    wikiUrl: mediaUrl(wiki.wiki_page_url || row.wiki_page_url || row.page_url),
    artist: text(row.artist || wiki.artist, ''),
    updatedAt: row.updated_at || row.changed_at || row.fetched_at,
  };
}

// Columns of the «Все поля» list that carry card text: shown without tags and service markers.
const textField = /^(text|flavor|notes|description|hero_description)(_[a-z]{2})?$/;
// Service columns: kept in the «JSON API» tab only.
const serviceField = /^(local_|source_hash$|.*_hash$|.*_sha256$|referenced_tags_json$|keyword_ids_json$)/;
const keywordFields = new Set(['mechanics_json', 'wiki_mechanics_json']);

export type FieldView = { key: string; label: string; value: unknown; text?: string };

/** The «Все поля» list: Russian labels, readable values, no JSON blobs and no service columns. */
export function readableFields(row: Row): FieldView[] {
  const views: FieldView[] = [];
  for (const [key, value] of Object.entries(row)) {
    const label = fieldLabel(key);
    if (serviceField.test(key)) continue;
    if (keywordFields.has(key)) {
      const { labels, unknown } = classifyMechanics(stringList(value));
      views.push({ key, label, value, text: [...labels, ...unknown].join(', ') });
      continue;
    }
    const decoded = decode(value);
    if (decoded !== null && typeof decoded === 'object') continue;
    if (textField.test(key) && typeof value === 'string')
      views.push({ key, label, value, text: plainCardText(value, key.endsWith('_en') ? 'en' : 'ru') });
    else if (key === 'card_set' && present(value))
      views.push({ key, label, value, text: setLabel(value) ?? String(value) });
    else if (key === 'spell_school' && present(value))
      views.push({ key, label, value, text: spellSchoolLabel(value) ?? String(value) });
    else if (key === 'class_slug' && present(value))
      views.push({ key, label, value, text: knownClassLabel(value) ?? String(value) });
    else if (key === 'formats' && present(value)) views.push({ key, label, value, text: formatList(value) });
    else if (/^(in_pool|duos_only|collectible)$/.test(key) && present(value))
      views.push({ key, label, value, text: yesNo(value) });
    else views.push({ key, label, value });
  }
  return views;
}
