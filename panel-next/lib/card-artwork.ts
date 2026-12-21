// Koloda is the API of game data and statistics; finished card pictures live at api.hs-manacost.ru. The panel
// therefore draws no card renders (the framed card with its text, golden, signature, diamond, animated), but it
// keeps every art (full, cropped, horizontal, in a frame) and the sections where the picture is the content.
import { record } from './model.ts';
import type { Row } from './types.ts';

// Section (`card_type`) and history entity names are the same for these.
const pictureSections = new Set(['hero', 'hero_skin', 'pet', 'coin', 'bartender_skin']);

/** Heroes, hero skins, pets and coins show all their pictures; `undefined` is a record of no card section. */
export const showsRenders = (cardType: string | undefined): boolean =>
  cardType === undefined || pictureSections.has(cardType);

/** True for a column that holds an art and not a finished card: `art_image`, `crop_image_url`, `framed_image`… */
export const isArtField = (key: string): boolean =>
  /(^|_)art(_|$)|crop|horizontal|framed|portrait/i.test(key.replace(/ \d+$/, ''));

/**
 * The same for a nested value named by its path, `wiki · gallery_json 1 · file_url`. Wiki lists keep the link in
 * `file_url` whatever it shows: only the gallery holds arts, `golden_cards_json` and the like are finished cards.
 */
export const isArtPath = (path: string): boolean => {
  const key = path.split(' · ').at(-1) ?? '';
  return key === 'file_url' ? /(^| · )gallery/i.test(path) : isArtField(key);
};

/** The record with the pictures its section may show: a card keeps only its arts, its golden version too. */
export function artRow(row: Row, cardType: string | undefined): Row {
  if (showsRenders(cardType)) return row;
  const arts = (source: Row) => Object.fromEntries(Object.entries(source).filter(([key]) => isArtField(key)));
  return { ...arts(row), golden_variant: arts(record(row.golden_variant)) };
}

const renderUrl = /\/v1\/(?:render|bgs)\/|\/uploads\/cards\//;

/** Statistics rows carry `image_url` without its kind: a card render is dropped, arts and portraits stay. */
export function withoutRenders<T extends { rows?: Row[]; columns?: { key: string }[] }>(data: T): T {
  const isRender = (row: Row) => typeof row.image_url === 'string' && renderUrl.test(row.image_url);
  if (!data.rows?.some(isRender)) return data;
  const rows = data.rows.map(row => {
    if (!isRender(row)) return row;
    const { image_url: _render, ...rest } = row;
    return rest;
  });
  const columns = rows.some(row => row.image_url)
    ? data.columns
    : data.columns?.filter(column => column.key !== 'image_url');
  return { ...data, rows, columns };
}
