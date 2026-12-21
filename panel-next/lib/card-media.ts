// Every picture of one card, grouped by kind, for the gallery in the card inspector. Pure, so it is unit-tested.
import { mediaUrl, record } from './model.ts';
import type { Row } from './types.ts';

export type MediaKind =
  | 'render'
  | 'card'
  | 'art'
  | 'horizontal'
  | 'golden'
  | 'signature'
  | 'diamond'
  | 'golden-animated'
  | 'signature-animated'
  | 'diamond-animated';

export type MediaItem = {
  id: MediaKind;
  /** Russian caption of the thumbnail and of the large view. */
  label: string;
  type: 'image' | 'video';
  /** Pictures to try in turn (a broken first link falls through to the next). Empty for a video. */
  urls: string[];
  /** The video file; '' for a picture. */
  video: string;
  /** Still frame of a video, also its thumbnail; '' when the card has no still of that version. */
  poster: string;
  /** Golden background behind the picture. */
  golden: boolean;
};

export type MediaRender = { url: string; lang: string };

const VIDEO = /\.(?:mp4|webm|mov|m4v)(?:[?#]|$)/i;

/** Language of a render as it is printed on the thumbnail: «EN», «RU». */
const langName = (lang: string) => lang.trim().toUpperCase();

/**
 * The gallery of a card: the render in the chosen language first, then the plain card, full art,
 * horizontal art, golden, signature and diamond versions and the animated ones. A link is shown once.
 */
export function cardMedia(row: Row, render?: MediaRender | null): MediaItem[] {
  const golden = record(row.golden_variant);
  const list = (...values: unknown[]) => [...new Set(values.map(mediaUrl).filter(Boolean))];
  const still = {
    card: list(
      row.card_image,
      row.card_image_url,
      row.image_url,
      row.static_image_url,
      row.hero_image_url,
      row.local_image_url,
    ),
    art: list(
      row.art_image,
      row.full_art_url,
      row.local_wiki_full_art_url,
      row.wiki_full_art_url,
      row.hero_full_art_url,
      row.art_image_url,
      row.local_full_art_url,
    ),
    horizontal: list(row.horizontal_image_url, row.local_crop_image_url, row.crop_image_url),
    golden: list(
      row.golden_image,
      golden.card_image,
      row.golden_image_url,
      row.image_gold_url,
      row.local_gold_image_url,
      golden.art_image,
    ),
    signature: list(row.image_signature_url),
    diamond: list(row.image_diamond_url),
  };
  const animated = {
    golden: mediaUrl(row.animated_gold_url),
    signature: mediaUrl(row.animated_signature_url),
    diamond: mediaUrl(row.animated_diamond_url),
  };
  const seen = new Set<string>();
  const items: MediaItem[] = [];
  const addImage = (id: MediaKind, label: string, urls: string[], isGolden = false) => {
    const fresh = urls.filter(url => !seen.has(url));
    if (!fresh.length) return;
    for (const url of fresh) seen.add(url);
    items.push({ id, label, type: 'image', urls: fresh, video: '', poster: '', golden: isGolden });
  };
  const addAnimated = (id: MediaKind, label: string, url: string, poster: string[], isGolden: boolean) => {
    if (!url || seen.has(url)) return;
    seen.add(url);
    const frame = poster[0] || still.card[0] || '';
    if (VIDEO.test(url))
      items.push({ id, label, type: 'video', urls: [], video: url, poster: frame, golden: isGolden });
    else items.push({ id, label, type: 'image', urls: [url], video: '', poster: '', golden: isGolden });
  };

  if (render?.url) addImage('render', `Рендер · ${langName(render.lang)}`, [mediaUrl(render.url)]);
  addImage('card', 'Обычная', still.card);
  addImage('art', 'Полный арт', still.art);
  addImage('horizontal', 'Горизонтальный арт', still.horizontal);
  addImage('golden', 'Золотая', still.golden, true);
  addImage('signature', 'Сигнатурная', still.signature);
  addImage('diamond', 'Бриллиантовая', still.diamond);
  addAnimated('golden-animated', 'Золотая · анимация', animated.golden, still.golden, true);
  addAnimated('signature-animated', 'Сигнатурная · анимация', animated.signature, still.signature, false);
  addAnimated('diamond-animated', 'Бриллиантовая · анимация', animated.diamond, still.diamond, false);
  return items;
}

/** The picture a thumbnail shows: the first link of a picture, the still frame of a video. */
export const thumbnailOf = (item: MediaItem): string =>
  item.type === 'video' ? item.poster : item.urls[0] || '';

/** Index of the chosen item; an unknown or empty choice means the first one. */
export function chosenIndex(items: MediaItem[], choice: string | null): number {
  const index = items.findIndex(item => item.id === choice);
  return index < 0 ? 0 : index;
}
