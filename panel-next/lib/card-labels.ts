// Russian wording for HearthstoneJSON / Blizzard codes shown on a card: sets, keywords, spell schools.
// One dictionary per kind; a code that is not here never reaches a badge (see `classifyMechanics`).
// Every name is official ru-ru wording; tests/fixtures/card-labels-official.json keeps the source of each.
// No official name (EXPERT1, KABAL, ...): the code stays out on purpose and shows as «(код)».

const key = (value: unknown) =>
  String(value ?? '')
    .trim()
    .toUpperCase()
    .replace(/[\s-]+/g, '_');

export const setLabels: Record<string, string> = {
  CORE: 'Основные наборы',
  LEGACY: 'Прошлые наборы',
  EVENT: 'Событие',
  NAXX: 'Проклятие Наксрамаса',
  GVG: 'Гоблины и гномы',
  BRM: 'Черная гора',
  TGT: 'Большой турнир',
  LOE: 'Лига исследователей',
  OG: 'Пробуждение древних богов',
  KARA: 'Вечеринка в Каражане',
  GANGS: 'Злачный город Прибамбасск',
  UNGORO: "Экспедиция в Ун'Горо",
  ICECROWN: 'Рыцари Ледяного Трона',
  LOOTAPALOOZA: 'Кобольды и катакомбы',
  GILNEAS: 'Ведьмин лес',
  BOOMSDAY: 'Проект Бумного дня',
  TROLL: 'Растахановы игрища',
  DALARAN: 'Возмездие теней',
  ULDUM: 'Спасители Ульдума',
  DRAGONS: 'Натиск драконов',
  YEAR_OF_THE_DRAGON: 'Пробуждение Галакронда',
  DEMON_HUNTER_INITIATE: 'Иллидари-посвященный',
  BLACK_TEMPLE: 'Руины Запределья',
  SCHOLOMANCE: 'Некроситет',
  DARKMOON_FAIRE: 'Ярмарка безумия',
  THE_BARRENS: 'Закаленные Степями',
  STORMWIND: 'Сплоченные Штормградом',
  ALTERAC_VALLEY: 'Разделенные Альтераком',
  THE_SUNKEN_CITY: 'Путешествие в Затонувший город',
  REVENDRETH: 'Убийство в замке Нафрия',
  RETURN_OF_THE_LICH_KING: 'Марш Короля-лича',
  BATTLE_OF_THE_BANDS: 'Фестиваль легенд',
  TITANS: 'ТИТАНЫ',
  WILD_WEST: 'Битва в Бесплодных землях',
  WHIZBANGS_WORKSHOP: 'Мастерская Чудастера',
  EMERALD_DREAM: 'Объятия Изумрудного Сна',
  THE_LOST_CITY: "Затерянный город Ун'Горо",
  TIME_TRAVEL: 'Сквозь потоки времени',
  ISLAND_VACATION: 'Раздор в тропиках',
  SPACE: 'Великая Запредельная Тьма',
  CATACLYSM: 'Катаклизм',
  PATH_OF_ARTHAS: 'Путь Артаса',
  BE: 'Власть Темной Империи',
  ESCAPEFROM_VIOLET_HOLD: 'Побег из Аметистовой крепости',
  WONDERS: 'Пещеры Времени',
};

/** Russian name of a set, or null for a code the dictionary does not know. */
export function setLabel(code: unknown): string | null {
  return setLabels[key(code)] ?? null;
}

export const spellSchoolLabels: Record<string, string> = {
  ARCANE: 'Тайная магия',
  FEL: 'Скверна',
  FIRE: 'Огонь',
  FROST: 'Лёд',
  HOLY: 'Свет',
  NATURE: 'Природа',
  SHADOW: 'Тьма',
};

export function spellSchoolLabel(code: unknown): string | null {
  return spellSchoolLabels[key(code)] ?? null;
}

export const mechanicLabels: Record<string, string> = {
  TAUNT: 'Провокация',
  SPELLPOWER: 'Урон от заклинаний',
  DIVINE_SHIELD: 'Божественный щит',
  CHARGE: 'Рывок',
  SECRET: 'Секрет',
  STEALTH: 'Маскировка',
  BATTLECRY: 'Боевой клич',
  FREEZE: 'Заморозка',
  WINDFURY: 'Неистовство ветра',
  DEATHRATTLE: 'Предсмертный хрип',
  COMBO: 'Серия приемов',
  OVERLOAD: 'Перегрузка',
  SILENCE: 'Немота',
  COUNTER: 'Отмена',
  IMMUNE: 'Неуязвимость',
  SPARE_PART: 'Запасные части',
  INSPIRE: 'Воодушевление',
  DISCOVER: 'Раскопка',
  QUEST: 'Задача',
  POISONOUS: 'Яд',
  ADAPT: 'Адаптация',
  LIFESTEAL: 'Похищение жизни',
  RECRUIT: 'Вербовка',
  ECHO: 'Эхо',
  RUSH: 'Натиск',
  OVERKILL: 'Сверхурон',
  MAGNETIC: 'Магнетизм',
  TWINSPELL: 'Дуплет',
  REBORN: 'Перерождение',
  OUTCAST: 'Изгой',
  SPELLBURST: 'Резонанс',
  SIDE_QUEST: 'Побочная задача',
  CORRUPT: 'Порча',
  TRADEABLE: 'Можно обменять',
  FRENZY: 'Бешенство',
  HONORABLE_KILL: 'Почетная победа',
  DREDGE: 'Улов',
  INFUSE: 'Насыщение',
  OVERHEAL: 'Сверхисцеление',
  MANATHIRST: 'Жажда маны',
  ELUSIVE: 'Неуловимость',
  FORGE: 'Ковка',
  TITAN: 'Титан',
  MINIATURIZE: 'Уменьшение',
  QUICKDRAW: 'Навскидку',
  EXCAVATE: 'Добыча',
  IMBUE: 'Зарядка',
  STARSHIP: 'Звездолет',
  COLOSSAL: 'Гигант',
  STARSHIP_PIECE: 'Часть звездолета',
  GIGANTIFY: 'Гигантизация',
  ENRAGED: 'Исступление',
  CHOOSE_ONE: 'Выберите эффект',
};

// Engine tags that mean nothing to a reader: dropped from the card, kept in the JSON.
const technical = new Set(
  [
    'ADJACENT_BUFF',
    'AFFECTED_BY_SPELL_POWER',
    'AURA',
    'COLLECTIONMANAGER_FILTER_MANA_EVEN',
    'DEATH_KNIGHT',
    'COLLECTIONMANAGER_FILTER_MANA_ODD',
    'FINISH_ATTACK_SPELL_ON_DAMAGE',
    'GEARS',
    'HEROPOWER_DAMAGE',
    'IMMUNETOSPELLPOWER',
    'INVISIBLEDEATHRATTLE',
    'MULTIPLY_BUFF_VALUE',
    'RECEIVES_DOUBLE_SPELLDAMAGE_BONUS',
    'START_OF_GAME_KEYWORD',
    'TRIGGER_VISUAL',
  ].map(key),
);

/** Keyword labels for display, plus the codes the dictionary has never seen (`unknown`). */
export function classifyMechanics(tokens: readonly string[]): { labels: string[]; unknown: string[] } {
  const labels = new Set<string>();
  const unknown = new Set<string>();
  for (const token of tokens) {
    const raw = String(token ?? '').trim();
    if (!raw) continue;
    const label = mechanicLabels[key(raw)];
    if (label) labels.add(label);
    else if (technical.has(key(raw))) continue;
    // Text that is already Russian (Battlegrounds notes) is shown as it is.
    else if (/[Ѐ-ӿ]/.test(raw)) labels.add(raw);
    else unknown.add(raw);
  }
  return { labels: [...labels], unknown: [...unknown] };
}
