// One place for how values read in the panel: dates, numbers, statuses and slugs.
// Pure functions only, so every section formats the same way and tests run without React.

export type Tone = 'good' | 'bad' | 'warning' | 'info' | 'neutral';
/** VaryloUI badge hue for each tone; warnings and info keep their own hues, never the accent. */
export const toneColor = {
  good: 'green',
  bad: 'red',
  warning: 'amber',
  info: 'blue',
  neutral: 'gray',
} as const satisfies Record<Tone, string>;
export type ValueKind =
  | 'text'
  | 'number'
  | 'percent'
  | 'date'
  | 'status'
  | 'boolean'
  | 'link'
  | 'image'
  | 'code'
  | 'card_type'
  | 'creature_type'
  | 'rarity'
  | 'class';

const locale = 'ru-RU';
const numberFormatter = new Intl.NumberFormat(locale, { maximumFractionDigits: 2 });
const dateTimeFormatter = new Intl.DateTimeFormat(locale, {
  day: '2-digit',
  month: 'short',
  year: 'numeric',
  hour: '2-digit',
  minute: '2-digit',
  timeZone: 'UTC',
});
const dayFormatter = new Intl.DateTimeFormat(locale, {
  day: '2-digit',
  month: 'short',
  year: 'numeric',
  timeZone: 'UTC',
});
const relativeFormatter = new Intl.RelativeTimeFormat(locale, { numeric: 'auto' });
const pluralRules = new Intl.PluralRules(locale);

const isBlank = (value: unknown) => value === null || value === undefined || value === '';

export function parseDate(value: unknown): Date | null {
  if (value instanceof Date) return Number.isFinite(value.getTime()) ? value : null;
  if (typeof value === 'number' && Number.isFinite(value)) {
    // PHP stores some moments as Unix seconds; JavaScript timestamps are milliseconds.
    return new Date(value < 1e12 ? value * 1000 : value);
  }
  if (typeof value !== 'string' || !value.trim()) return null;
  const raw = value.trim();
  // MariaDB "YYYY-MM-DD HH:MM:SS" carries no zone; the stack stores UTC.
  // The API also sends «YYYY-MM-DDTHH:MM:SS» without a zone (published_at): the same UTC, never the browser's zone.
  const iso = /^\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}(:\d{2}(\.\d+)?)?$/.test(raw)
    ? `${raw.replace(' ', 'T')}Z`
    : raw;
  const date = new Date(iso);
  return Number.isFinite(date.getTime()) ? date : null;
}

export function formatDateTime(value: unknown): string {
  const date = parseDate(value);
  return date ? `${dateTimeFormatter.format(date)} UTC` : '—';
}

/** Calendar day (as a day number) of a moment in a zone: the base of «вчера» and «N дн. назад». */
function dayNumber(date: Date, timeZone: string): number {
  const parts = zoneFormatter(`ymd|${timeZone}`, {
    year: 'numeric',
    month: 'numeric',
    day: 'numeric',
    timeZone,
  }).formatToParts(date);
  const part = (type: string) => Number(parts.find(item => item.type === type)?.value);
  return Date.UTC(part('year'), part('month') - 1, part('day')) / 86400000;
}

/**
 * Age of a moment for the panel: «только что», «5 мин назад», «2 ч назад», «вчера, 14:05», «3 дн. назад».
 * With `timeZone` the days are calendar days of that zone (what the clock next to the age shows) and «вчера»
 * carries the clock. Without it (server render, the zone is unknown) no calendar words are used: «1 дн. назад».
 */
export function formatAge(value: unknown, now: number = Date.now(), timeZone?: string): string {
  return formatAgeParts(value, now, timeZone).text;
}

/** The age text and whether it already carries the clock («вчера, 11:45»), so a caller never guesses from the text. */
export function formatAgeParts(
  value: unknown,
  now: number = Date.now(),
  timeZone?: string,
): { text: string; hasClock: boolean } {
  const plain = (text: string) => ({ text, hasClock: false });
  const date = parseDate(value);
  if (!date) return plain('—');
  const seconds = (now - date.getTime()) / 1000;
  const distance = Math.abs(seconds);
  if (distance < 45) return plain('только что');
  const past = seconds > 0;
  const wrap = (unit: string) => plain(past ? `${unit} назад` : `через ${unit}`);
  // Whole units, rounded down: 59 min 30 s is «59 мин», never «60 мин»; 23 h 30 min is «23 ч».
  if (distance < 3600) return wrap(`${Math.max(1, Math.floor(distance / 60))} мин`);
  if (distance < 86400) return wrap(`${Math.floor(distance / 3600)} ч`);
  const days = timeZone
    ? Math.abs(dayNumber(new Date(now), timeZone) - dayNumber(date, timeZone))
    : Math.floor(distance / 86400);
  if (days === 1 && timeZone) {
    const clock = clockFormatter(timeZone).format(date);
    return { text: past ? `вчера, ${clock}` : `завтра, ${clock}`, hasClock: true };
  }
  if (days < 30) return wrap(`${Math.max(1, days)} дн.`);
  const exactDays = Math.floor(distance / 86400);
  if (exactDays < 360) return wrap(`${Math.max(1, Math.floor(exactDays / 30))} мес.`);
  return wrap(`${Math.max(1, Math.floor(exactDays / 365))} г.`);
}

const zoneFormatters = new Map<string, Intl.DateTimeFormat>();
function zoneFormatter(key: string, options: Intl.DateTimeFormatOptions): Intl.DateTimeFormat {
  let formatter = zoneFormatters.get(key);
  if (!formatter) {
    formatter = new Intl.DateTimeFormat(locale, options);
    zoneFormatters.set(key, formatter);
  }
  return formatter;
}
const clockFormatter = (timeZone: string) =>
  zoneFormatter(`clock|${timeZone}`, { hour: '2-digit', minute: '2-digit', hour12: false, timeZone });

/** «09 дек., 14:00» in the given zone (the viewer's by default); the year appears only when it is not the current one. */
export function formatLocalDateTime(
  value: unknown,
  timeZone?: string,
  now: number = Date.now(),
  withClock = true,
): string {
  const date = parseDate(value);
  if (!date) return '—';
  const zone = timeZone ?? Intl.DateTimeFormat().resolvedOptions().timeZone;
  const yearOf = (moment: Date) =>
    zoneFormatter(`year|${zone}`, { year: 'numeric', timeZone: zone }).format(moment);
  const withYear = yearOf(date) !== yearOf(new Date(now));
  return zoneFormatter(`dt|${withYear}|${withClock}|${zone}`, {
    day: '2-digit',
    month: 'short',
    ...(withYear ? { year: 'numeric' } : {}),
    ...(withClock ? { hour: '2-digit', minute: '2-digit', hour12: false } : {}),
    timeZone: zone,
  }).format(date);
}

export function formatDay(value: unknown): string {
  const date = parseDate(value);
  return date ? dayFormatter.format(date) : '—';
}

export function formatRelative(value: unknown, now: number = Date.now()): string {
  const date = parseDate(value);
  if (!date) return '—';
  const seconds = (date.getTime() - now) / 1000;
  const distance = Math.abs(seconds);
  if (distance < 45) return 'только что';
  if (distance < 45 * 60) return relativeFormatter.format(Math.round(seconds / 60), 'minute');
  if (distance < 22 * 3600) return relativeFormatter.format(Math.round(seconds / 3600), 'hour');
  if (distance < 26 * 86400) return relativeFormatter.format(Math.round(seconds / 86400), 'day');
  return formatDay(date);
}

// A planned run that is already behind must not read like a past event ("24 дня назад").
// Schedulers start a few minutes late, so a short delay still reads as "сейчас".
export function formatSchedule(
  value: unknown,
  now: number = Date.now(),
): { label: string; overdue: boolean } {
  const date = parseDate(value);
  if (!date) return { label: '—', overdue: false };
  const late = (now - date.getTime()) / 1000;
  if (late <= 0) return { label: formatRelative(date, now), overdue: false };
  if (late < 5 * 60) return { label: 'сейчас', overdue: false };
  const minutes = Math.round(late / 60);
  const hours = Math.round(late / 3600);
  const days = Math.round(late / 86400);
  const delay =
    minutes < 90
      ? countLabel(minutes, { one: 'минуту', few: 'минуты', many: 'минут' })
      : hours < 36
        ? countLabel(hours, { one: 'час', few: 'часа', many: 'часов' })
        : countLabel(days, { one: 'день', few: 'дня', many: 'дней' });
  return { label: `просрочен на ${delay}`, overdue: true };
}

function toNumber(value: unknown): number | null {
  if (typeof value === 'number') return Number.isFinite(value) ? value : null;
  if (typeof value === 'string' && value.trim() !== '' && Number.isFinite(Number(value)))
    return Number(value);
  return null;
}

// A share as the backends send it: a number, "58.5", "7.98%" or "58,5 %". Always in percent units.
function toPercentNumber(value: unknown): number | null {
  if (typeof value === 'number') return Number.isFinite(value) ? value : null;
  if (typeof value !== 'string') return null;
  const clean = value
    .replace(/[\s\u00a0]/g, '')
    .replace(/%$/, '')
    .replace(',', '.');
  return /^[+-]?(\d+\.?\d*|\.\d+)([eE][+-]?\d+)?$/.test(clean) ? Number(clean) : null;
}

export function formatNumber(value: unknown): string {
  const number = toNumber(value);
  return number === null ? (isBlank(value) ? '—' : String(value)) : numberFormatter.format(number);
}

const twoDecimals = new Intl.NumberFormat(locale, { minimumFractionDigits: 2, maximumFractionDigits: 2 });

/** A plain number with exactly two decimals (`3,98`, `4,00`), e.g. an average placement; `—` for a missing value. */
export function formatTwoDecimals(value: unknown): string {
  const number = toNumber(value);
  return number === null ? '—' : twoDecimals.format(number);
}

const percentFormatter = new Intl.NumberFormat(locale, {
  minimumFractionDigits: 1,
  maximumFractionDigits: 1,
});
const smallPercentFormatter = new Intl.NumberFormat(locale, {
  minimumFractionDigits: 2,
  maximumFractionDigits: 2,
});

/**
 * The one reading of a share everywhere: percent units in (52.3, "7.98%", "58,5 %" all mean percent),
 * `58,5 %` out (comma, U+00A0 before the sign). One decimal; a value between 0 and 1 % keeps two so
 * it does not collapse to `0,0 %`. Never `style: 'percent'`, which would multiply by 100.
 */
export function formatPercent(value: unknown): string {
  const number = toPercentNumber(value);
  if (number === null) return '—';
  const small = Math.abs(number) > 0 && Math.abs(number) < 1;
  const text = (small ? smallPercentFormatter : percentFormatter).format(number);
  // 0,004 would read "0,00 %": show a plain zero instead.
  const zero = /^[-\u2212]?0,0+$/.test(text);
  return `${zero ? percentFormatter.format(0) : text}\u00a0%`;
}

export function plural(value: number, forms: { one: string; few: string; many: string }): string {
  const form = pluralRules.select(value);
  return form === 'one' ? forms.one : form === 'few' ? forms.few : forms.many;
}

export function countLabel(value: number, forms: { one: string; few: string; many: string }): string {
  return `${numberFormatter.format(value)} ${plural(value, forms)}`;
}

export function yesNo(value: unknown): string {
  if (isBlank(value)) return '—';
  const normalized = String(value).toLowerCase();
  return ['1', 'true', 'yes', 'да'].includes(normalized) ? 'Да' : 'Нет';
}

export const cardTypeLabels: Record<string, string> = {
  minion: 'Существо',
  spell: 'Заклинание',
  battleground_spell: 'Заклинание таверны',
  tavern_spell: 'Заклинание таверны',
  hero: 'Герой',
  hero_power: 'Сила героя',
  hero_skin: 'Скин героя',
  weapon: 'Оружие',
  location: 'Локация',
  buddy: 'Напарник',
  pet: 'Питомец',
  coin: 'Монетка',
  trinket: 'Аксессуар',
  anomaly: 'Аномалия',
  quest: 'Квест',
  reward: 'Награда',
  darkmoon_prize: 'Приз Ярмарки',
  timewarped: 'Хрономальная карта',
  constructed: 'Стандарт / Вольный',
};

// Same wording as creature_types() in panel/api/index.php.
export const tribeLabels: Record<string, string> = {
  aberration: 'Аберрация',
  all: 'Общие',
  undead: 'Нежить',
  dragon: 'Дракон',
  mech: 'Механизм',
  mechanical: 'Механизм',
  murloc: 'Мурлок',
  demon: 'Демон',
  quilboar: 'Свинобраз',
  naga: 'Нага',
  pirate: 'Пират',
  beast: 'Зверь',
  elemental: 'Элементаль',
  draenei: 'Дренеи',
  totem: 'Тотем',
};

export const rarityLabels: Record<string, string> = {
  free: 'Базовая',
  common: 'Обычная',
  rare: 'Редкая',
  epic: 'Эпическая',
  legendary: 'Легендарная',
};

export const scopeLabels: Record<string, string> = {
  'database:read': 'Чтение базы',
  admin: 'Управление API',
  'tokens:manage': 'Управление токенами',
};

/** Label from a slug table, or null for a slug it does not list. */
export function knownLabel(table: Record<string, string>, value: unknown): string | null {
  return isBlank(value) ? null : (table[String(value).toLowerCase()] ?? null);
}

export function slugLabel(table: Record<string, string>, value: unknown): string {
  if (isBlank(value)) return '—';
  const raw = String(value);
  return table[raw.toLowerCase()] ?? raw;
}

const statuses: Record<string, [string, Tone]> = {
  ok: ['В норме', 'good'],
  success: ['Успешно', 'good'],
  succeeded: ['Успешно', 'good'],
  fresh: ['Свежие данные', 'good'],
  available: ['Доступна', 'good'],
  ready: ['Готово', 'good'],
  matched: ['Совпадает', 'good'],
  active: ['Активен', 'good'],
  warning: ['Внимание', 'warning'],
  cached: ['Из кэша', 'warning'],
  stale: ['Устарело', 'warning'],
  provisional: ['Предварительно', 'warning'],
  fallback: ['Резервный набор', 'warning'],
  lkg: ['Резервный набор', 'warning'],
  degraded: ['Частично', 'warning'],
  partial: ['Частично', 'warning'],
  error: ['Ошибка', 'bad'],
  failed: ['Ошибка', 'bad'],
  failure: ['Ошибка', 'bad'],
  missing: ['Нет данных', 'bad'],
  unavailable: ['Недоступно', 'bad'],
  lock_timeout: ['Ждал блокировку', 'bad'],
  revoked: ['Отозван', 'bad'],
  expired: ['Истёк', 'bad'],
  running: ['Выполняется', 'info'],
  queued: ['В очереди', 'info'],
  pending: ['Ожидает', 'info'],
  preview: ['Анонс', 'info'],
  removed: ['Убрана', 'neutral'],
  skipped: ['Пропущено', 'neutral'],
  paused: ['Пауза', 'neutral'],
  disabled: ['Отключено', 'neutral'],
  not_due: ['Не по расписанию', 'neutral'],
};

export function statusMeta(value: unknown): { label: string; tone: Tone } {
  if (isBlank(value)) return { label: '—', tone: 'neutral' };
  const raw = String(value);
  const known = statuses[raw.toLowerCase()];
  if (known) return { label: known[0], tone: known[1] };
  // Unknown values keep their wording; the tone follows the PHP panel's heuristics.
  const normalized = raw.toLowerCase();
  const tone: Tone = /error|fail|проблем|ошиб/.test(normalized)
    ? 'bad'
    : /cache|stale|устар|последн|резерв/.test(normalized)
      ? 'warning'
      : 'neutral';
  return { label: raw, tone };
}

const tones: Tone[] = ['good', 'bad', 'warning', 'info', 'neutral'];
export function toneOf(value: unknown): Tone {
  const raw = String(value ?? '').toLowerCase();
  if ((tones as string[]).includes(raw)) return raw as Tone;
  if (['success', 'ok', 'positive'].includes(raw)) return 'good';
  if (['danger', 'error', 'negative', 'critical'].includes(raw)) return 'bad';
  if (['warn', 'attention'].includes(raw)) return 'warning';
  return 'neutral';
}

const fieldLabels: Record<string, string> = {
  id: 'ID записи',
  name: 'Название',
  name_ru: 'Название RU',
  name_en: 'Название EN',
  name_russian: 'Название RU',
  card_id: 'ID карты',
  dbf: 'Код DBF',
  dbf_id: 'Код DBF',
  dbfid: 'Код DBF',
  warnings: 'Предупреждения',
  tavern_tier: 'Уровень таверны',
  attack: 'Атака',
  health: 'Здоровье',
  armor: 'Броня',
  mana_cost: 'Мана',
  creature_type: 'Тип существа',
  card_type: 'Категория',
  rarity: 'Редкость',
  card_set: 'Набор',
  artist: 'Художник',
  in_pool: 'В пуле',
  duos_only: 'Только дуо',
  collectible: 'Коллекционная',
  notes: 'Описание',
  text_ru: 'Текст RU',
  text_en: 'Текст EN',
  status: 'Состояние',
  state: 'Состояние',
  source: 'Источник',
  source_id: 'Источник',
  updated_at: 'Обновлено',
  created_at: 'Создано',
  changed_at: 'Изменено',
  fetched_at: 'Последнее обновление',
  first_seen_at: 'Впервые замечена',
  last_seen_at: 'Последний импорт',
  golden_variant: 'Золотая версия',
  card_image: 'Карта',
  golden_image: 'Золотая карта',
  art_image: 'Арт',
  framed_image: 'Арт в рамке',
  horizontal_image_url: 'Горизонтальный арт',
  image_url: 'Изображение',
  rows: 'Строк',
  slug: 'Адрес (slug)',
  flavor_ru: 'Флейвор RU',
  flavor_en: 'Флейвор EN',
  class_slug: 'Класс',
  class_name_ru: 'Класс',
  rarity_name_ru: 'Редкость',
  minion_type: 'Тип существа',
  spell_school: 'Школа заклинаний',
  mechanics_json: 'Механики',
  wiki_mechanics_json: 'Механики (Wiki)',
  formats: 'Форматы',
  durability: 'Прочность',
  tier_value: 'Уровень таверны',
  hero_description: 'Описание героя',
};

export function fieldLabel(key: string): string {
  if (fieldLabels[key]) return fieldLabels[key];
  if (fieldLabels[key.toLowerCase()]) return fieldLabels[key.toLowerCase()];
  const words = key.replace(/_/g, ' ').trim();
  return words ? words.charAt(0).toLocaleUpperCase(locale) + words.slice(1) : key;
}

/** Known Russian wording of a field, or null. */
export function knownFieldLabel(key: string): string | null {
  return fieldLabels[key] ?? fieldLabels[key.toLowerCase()] ?? null;
}

/**
 * Column header: the backend's label, but a header without Russian (the field's own key `card_id`, `dbfId`, «Card ID»)
 * of a key with a known name is replaced by that name; anything else stays as given (#225, #226).
 */
export function columnLabel(key: string, label: unknown): string {
  const given = typeof label === 'string' ? label.trim() : '';
  const known = knownFieldLabel(key);
  return known && !/[а-яё]/i.test(given) ? known : given || key;
}

/** Heading of an extra block of a module answer: a known name, else a neutral Russian one (#226). */
export function extraLabel(key: string): string {
  return knownFieldLabel(key) ?? 'Дополнительные данные';
}

// Infers how to show a field when the backend gives no column type; mirrors panel/assets/analytics.js.
export function inferKind(key: string, value?: unknown): ValueKind {
  const name = key.toLowerCase();
  if (['card_type'].includes(name)) return 'card_type';
  if (['creature_type', 'minion_type', 'race'].includes(name)) return 'creature_type';
  if (name === 'rarity') return 'rarity';
  // cardClass (HearthstoneJSON, DRUID), class_name ("Druid"), class (decks): one wording for all of them (#223).
  if (/^(card_?class|player_?class|class|class_name)$/.test(name)) return 'class';
  if (['status', 'state', 'availability_status', 'health_state'].includes(name)) return 'status';
  if (/^(in_pool|duos_only|collectible|is_[a-z_]+|has_[a-z_]+)$/.test(name) || typeof value === 'boolean')
    return 'boolean';
  if (/(image|art|portrait|crop|thumbnail)(_url)?$/.test(name)) return 'image';
  if (/(?:^|_)(?:url|link)$/.test(name)) return 'link';
  if (/date|_at$|fetched/.test(name)) return 'date';
  if (/rate|winrate|popularity|percentage|share|first_place/.test(name)) return 'percent';
  // Identifiers are copied verbatim; digit grouping would make "69000" read as "69 000".
  if (/(^|_)(id|card_id|dbf|dbf_id|hash|sha256|code)$/.test(name)) return name === 'id' ? 'text' : 'code';
  if (typeof value === 'number') return 'number';
  return 'text';
}

/**
 * The kind a cell is shown as. A backend that declares `text` for a class column (cardClass) still gets the
 * class wording: every other declared kind is kept as it is (#223).
 */
export function cellKind(declared: ValueKind | undefined, key: string, value?: unknown): ValueKind {
  const inferred = inferKind(key, value);
  return declared === 'text' && inferred === 'class' ? 'class' : (declared ?? inferred);
}

// Plain-text rendering for any kind; components add markup (badges, links, images) on top.
export function formatValue(kind: ValueKind, value: unknown): string {
  if (isBlank(value)) return '—';
  switch (kind) {
    case 'number':
      return formatNumber(value);
    case 'percent':
      return formatPercent(value);
    case 'date':
      return formatDateTime(value);
    case 'status':
      return statusMeta(value).label;
    case 'boolean':
      return yesNo(value);
    case 'card_type':
      return slugLabel(cardTypeLabels, value);
    case 'creature_type':
      return slugLabel(tribeLabels, value);
    case 'rarity':
      return slugLabel(rarityLabels, value);
    case 'class':
      return classLabel(value);
    default:
      return typeof value === 'object' ? JSON.stringify(value) : String(value);
  }
}

// Statistics filters: the wording of panel/partials/analytics-dashboard.php.
const paramLabels: Record<string, string> = {
  format: 'Формат',
  format_name: 'Формат',
  rank: 'Ранг',
  rank_range: 'Ранг',
  game_type: 'Тип игры',
  period: 'Период',
  mode: 'Режим',
  rating: 'Рейтинг',
  arena_source: 'Режим / источник',
  card_rank: 'Рейтинг карт',
  card_period: 'Период карт',
  card_name: 'Карта',
  class_name: 'Класс',
  q: 'Поиск',
  min_games: 'Минимум игр',
  order: 'Порядок',
  sort: 'Сортировка',
  tavern_tier: 'Уровень таверны',
  provider: 'Провайдер',
  days: 'Период',
  source_id: 'Источник',
};

// Keys are matched case-insensitively: the backends send both "standard" and "STANDARD".
const formatLabels = { standard: 'Стандарт', wild: 'Вольный' };
const optionLabels: Record<string, Record<string, string>> = {
  format: formatLabels,
  format_name: formatLabels,
  game_type: {
    ranked_standard: 'Рейтинговый стандарт',
    ranked_wild: 'Рейтинговый вольный',
    ranked_twist: 'Рейтинговый Твист',
  },
  mode: { solo: 'Соло', duos: 'Дуо' },
  // Deck libraries of the «Колоды» filter: the site, not the source id.
  source_id: {
    hearthstone_decks: 'Hearthstone-Decks',
    metastats_decks: 'MetaStats',
    vicious_syndicate_radars: 'Vicious Syndicate',
  },
  rank: {
    all: 'Все ранги',
    bronze_plat: 'Бронза – Платина',
    diamond: 'Алмаз',
    diamond_4to1: 'Алмаз 4–1',
    diamond_to_legend: 'Алмаз – Легенда',
    legend: 'Легенда',
    top_5k: 'Топ 5000',
    top_legend: 'Топ легенды',
    top_500: 'Топ 500',
    top_100: 'Топ 100',
  },
  rank_range: {
    legend: 'Легенда',
    diamond_four_through_diamond_one: 'Алмаз 4–1',
    diamond: 'Алмаз',
    bronze_through_gold: 'Бронза – Золото',
  },
  period: {
    past_3_hours: '3 часа',
    past_6_hours: '6 часов',
    past_day: '24 часа',
    past_3_days: '3 дня',
    past_week: '7 дней',
    past_2_weeks: '14 дней',
    past_30_days: '30 дней',
    black_empire: 'Чёрная империя',
    black_empire_ban: 'Баны',
  },
  rating: {
    '100': 'Все игроки',
    '50': 'Лучшие 50 %',
    '25': 'Лучшие 25 %',
    '10': 'Лучшие 10 %',
    '1': 'Лучший 1 %',
  },
  arena_source: {
    firestone: 'Обычная · Firestone',
    hsreplay: 'Обычная · HSReplay',
    underground: 'Подпольная · Firestone',
  },
  card_rank: { platinum: 'Платина', diamond: 'Алмаз', diamond_4_1: 'Алмаз 4–1', legend: 'Легенда' },
  card_period: { '1d': '24 часа', '3d': '3 дня', '7d': '7 дней', '14d': '14 дней', patch: 'Текущий патч' },
  order: { asc: 'По возрастанию', desc: 'По убыванию' },
  sort: { games: 'Игры', winrate: 'Винрейт', popularity: 'Популярность', name: 'Название' },
  provider: {
    all: 'Все провайдеры',
    decodo: 'Decodo',
    scrape_do: 'Scrape.do',
    firecrawl: 'Firecrawl',
    scrapfly: 'Scrapfly',
  },
  days: { '7': '7 дней', '30': '30 дней' },
};

/** A hint under a typed filter and the example in its field: the format of a value the owner types in. */
const paramHints: Record<string, { hint: string; placeholder: string }> = {
  source_id: {
    hint: 'id источника из списка, например hsreplay_meta_archetypes',
    placeholder: 'id источника',
  },
};
export const paramHint = (key: string): string | undefined => paramHints[key]?.hint;
export const paramPlaceholder = (key: string): string | undefined => paramHints[key]?.placeholder;

export function paramLabel(key: string): string {
  return paramLabels[key] ?? fieldLabel(key);
}

/**
 * Finite value sets the panel can offer when the answer carries no `options`: rolling periods (patches
 * come from the data), classes and formats. Class and format filters start with «Все» (empty = no filter).
 * The class values are the upper-case spelling both backends accept (HSReplay matches it exactly, the
 * decks table compares case-insensitively).
 */
export function knownOptionValues(param: string): string[] {
  if (param === 'class_name')
    return [
      '',
      ...Object.keys(classLabels)
        .filter(key => key !== 'neutral')
        .map(key => key.toUpperCase()),
    ];
  if (param === 'format_name') return ['', 'standard', 'wild'];
  // Labels of the deck-source list are not a list for the (free-text) provider source field.
  if (param === 'source_id') return [];
  const values = Object.keys(optionLabels[param] ?? {});
  return param === 'period' ? values.filter(value => value.startsWith('past_')) : values;
}

/** Text that may hold shares ("98,19%", "цель 99%") written in the one shape of `formatPercent`. */
export function normalizeShares(text: string): string {
  return text.replace(/(\d+(?:[.,]\d+)?)\s?%/g, (_, number: string) => formatPercent(number));
}

/** The Russian wording of a filter value: "past_day" → «24 часа», "patch_37.0.2" → «Патч 37.0.2». */
export function optionLabel(param: string, value: string): string {
  const raw = String(value);
  if (raw === '' && ['class_name', 'format_name', 'tavern_tier', 'source_id'].includes(param)) return 'Все';
  if (param === 'class_name') return classLabel(raw);
  const known = optionLabels[param]?.[raw] ?? optionLabels[param]?.[raw.toLowerCase()];
  if (known) return known;
  if (param === 'period' || param === 'card_period') {
    const patch = /^patch_(.+)$/i.exec(raw);
    if (patch) return `Патч ${patch[1]}`;
    const past = /^past_(\d+)_(hours?|days?)$/.exec(raw);
    if (past) {
      const amount = Number(past[1]);
      return past[2].startsWith('hour')
        ? countLabel(amount, { one: 'час', few: 'часа', many: 'часов' })
        : countLabel(amount, { one: 'день', few: 'дня', many: 'дней' });
    }
  }
  if (param === 'min_games' && toNumber(raw) !== null) return formatNumber(raw);
  return raw;
}

// Reliability windows arrive as "24h" / "7d".
export function windowLabel(value: string): string {
  const match = /^(\d+)([hd])$/.exec(value);
  if (!match) return value;
  const amount = Number(match[1]);
  return match[2] === 'h'
    ? countLabel(amount, { one: 'час', few: 'часа', many: 'часов' })
    : countLabel(amount, { one: 'день', few: 'дня', many: 'дней' });
}

// Blizzard slugs ("demon-hunter") and HearthstoneJSON codes ("DEMONHUNTER") both map here.
const classLabels: Record<string, string> = {
  deathknight: 'Рыцарь смерти',
  demonhunter: 'Охотник на демонов',
  druid: 'Друид',
  hunter: 'Охотник',
  mage: 'Маг',
  paladin: 'Паладин',
  priest: 'Жрец',
  rogue: 'Разбойник',
  shaman: 'Шаман',
  warlock: 'Чернокнижник',
  warrior: 'Воин',
  neutral: 'Нейтральная',
};
/** Russian class name, or null when the code is not a known class (it then stays out of badges). */
export function knownClassLabel(value: unknown): string | null {
  if (isBlank(value)) return null;
  return (
    classLabels[
      String(value)
        .toLowerCase()
        .replace(/[^a-z]/g, '')
    ] ?? null
  );
}
export function classLabel(value: unknown): string {
  if (isBlank(value)) return '—';
  return (
    classLabels[
      String(value)
        .toLowerCase()
        .replace(/[^a-z]/g, '')
    ] ?? String(value)
  );
}

type TableColumn = { key: string; type?: string };

/** Tone of a status cell: an explicit `<key>_tone` from the backend wins over the wording. */
export function cellTone(row: Record<string, unknown>, key: string): Tone {
  const explicit = row[key + '_tone'];
  return isBlank(explicit) ? statusMeta(row[key]).tone : toneOf(explicit);
}

/** A row needs attention when any of its status columns reads as a warning or an error. */
export function rowNeedsAttention(row: Record<string, unknown>, columns: TableColumn[]): boolean {
  return columns.some(
    column =>
      (column.type === 'status' || (!column.type && inferKind(column.key) === 'status')) &&
      ['bad', 'warning'].includes(cellTone(row, column.key)),
  );
}

/** Case- and ё-insensitive match against the plain values of the given columns. */
export function rowMatches(row: Record<string, unknown>, columns: TableColumn[], query: string): boolean {
  const fold = (value: string) => value.toLowerCase().replace(/ё/g, 'е');
  const needle = fold(query.trim());
  if (!needle) return true;
  return columns.some(column => {
    const value = row[column.key];
    if (isBlank(value) || typeof value === 'object') return false;
    if (fold(String(value)).includes(needle)) return true;
    // A cell shows «Друид» for DRUID: the search finds what the reader sees.
    const kind = cellKind(column.type as ValueKind | undefined, column.key, value);
    return kind === 'class' && fold(classLabel(value)).includes(needle);
  });
}
