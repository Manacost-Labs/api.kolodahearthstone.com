// Russian wording for HearthstoneJSON / Blizzard codes shown on a card: sets, keywords, spell schools.
// One dictionary per kind; a code that is not here never reaches a badge (see `classifyMechanics`).

const key = (value: unknown) =>
  String(value ?? '')
    .trim()
    .toUpperCase()
    .replace(/[\s-]+/g, '_');

export const setLabels: Record<string, string> = {
  CORE: 'Базовый набор',
  LEGACY: 'Наследие',
  EXPERT1: 'Классический набор',
  EVENT: 'Особые события',
  NAXX: 'Наксрамас',
  GVG: 'Гоблины и гномы',
  BRM: 'Чёрная гора',
  TGT: 'Большой турнир',
  LOE: 'Лига исследователей',
  OG: 'Старые боги',
  KARA: 'Одна ночь в Каражане',
  GANGS: 'Закоулки Прибамбасска',
  UNGORO: "Путешествие в Ун'Горо",
  ICECROWN: 'Рыцари Ледяного Трона',
  LOOTAPALOOZA: 'Кобольды и катакомбы',
  GILNEAS: 'Ведьмин лес',
  BOOMSDAY: 'Проект Бумного дня',
  TROLL: 'Растахановы игрища',
  DALARAN: 'Восстание Теней',
  ULDUM: 'Спасители Ульдума',
  DRAGONS: 'Господство драконов',
  YEAR_OF_THE_DRAGON: 'Пробуждение Галакронда',
  ESCAPEFROM_VIOLET_HOLD: 'Побег из Аметистовой цитадели',
  DEMON_HUNTER_INITIATE: 'Охотник на демонов: посвящение',
  BLACK_TEMPLE: 'Пепел Запределья',
  SCHOLOMANCE: 'Школа некромантии',
  DARKMOON_FAIRE: 'Ярмарка безумия',
  THE_BARRENS: 'Закалённые в Степях',
  STORMWIND: 'Объединённые в Штормграде',
  ALTERAC_VALLEY: 'Альтеракская долина',
  THE_SUNKEN_CITY: 'Затонувший город',
  REVENDRETH: 'Убийство в замке Нафрия',
  RETURN_OF_THE_LICH_KING: 'Марш Короля-лича',
  BATTLE_OF_THE_BANDS: 'Фестиваль легенд',
  TITANS: 'Титаны',
  WILD_WEST: 'Большой Дикий Запад',
  WHIZBANGS_WORKSHOP: 'Мастерская Чудодея',
  EMERALD_DREAM: 'Изумрудный сон',
  THE_LOST_CITY: "Затерянный город Ун'Горо",
  TIME_TRAVEL: 'Путешествие по временным потокам',
  ISLAND_VACATION: 'Отпуск на острове',
  SPACE: 'Великая Тьма',
  CATACLYSM: 'Катаклизм',
  WONDERS: 'Чудеса Запредельности',
  PATH_OF_ARTHAS: 'Путь Артаса',
  BE: 'Чёрная империя',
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
  ADAPT: 'Адаптация',
  BATTLECRY: 'Боевой клич',
  CANT_ATTACK: 'Не может атаковать',
  CHARGE: 'Порыв',
  CHOOSE_ONE: 'Выбор одного',
  COLOSSAL: 'Колосс',
  COMBO: 'Серия приёмов',
  CORRUPT: 'Порча',
  COUNTER: 'Контрзаклинание',
  DEATH_KNIGHT: 'Рыцарь смерти',
  DEATHRATTLE: 'Предсмертный хрип',
  DISCOVER: 'Открытие',
  DIVINE_SHIELD: 'Божественный щит',
  DREDGE: 'Погружение',
  ECHO: 'Эхо',
  ELUSIVE: 'Неуловимость',
  ENRAGED: 'Гнев',
  EXCAVATE: 'Раскопка',
  FORGE: 'Ковка',
  FORGETFUL: 'Забывчивость',
  FREEZE: 'Заморозка',
  FRENZY: 'Бешенство',
  GIGANTIFY: 'Гигантизация',
  GRIMY_GOONS: 'Паршивая шайка',
  HONORABLE_KILL: 'Победный удар',
  IMBUE: 'Наделение',
  IMMUNE: 'Неуязвимость',
  INFUSE: 'Вливание',
  INSPIRE: 'Воодушевление',
  JADE_GOLEM: 'Нефритовый голем',
  JADE_LOTUS: 'Нефритовый лотос',
  KABAL: 'Кабал',
  LIFESTEAL: 'Похищение жизни',
  MAGNETIC: 'Магнетизм',
  MANATHIRST: 'Жажда маны',
  MINIATURIZE: 'Миниатюризация',
  OUTCAST: 'Изгнанник',
  OVERHEAL: 'Сверхисцеление',
  OVERKILL: 'Добивание',
  OVERLOAD: 'Перегрузка',
  POISONOUS: 'Яд',
  QUEST: 'Задание',
  QUICKDRAW: 'Быстрая стрельба',
  REBORN: 'Перерождение',
  RECRUIT: 'Вербовка',
  RUSH: 'Рывок',
  SECRET: 'Тайна',
  SIDE_QUEST: 'Побочное задание',
  SILENCE: 'Немота',
  SPARE_PART: 'Запчасть',
  SPELLBURST: 'Всплеск магии',
  SPELLPOWER: 'Урон от заклинаний',
  STARSHIP: 'Звездолёт',
  STARSHIP_PIECE: 'Деталь звездолёта',
  STEALTH: 'Незаметность',
  TAUNT: 'Провокация',
  TITAN: 'Титан',
  TRADEABLE: 'Обмен',
  TWINSPELL: 'Двойное заклинание',
  WINDFURY: 'Неистовство ветра',
};

// Engine tags that mean nothing to a reader: dropped from the card, kept in the JSON.
const technical = new Set(
  [
    'ADJACENT_BUFF',
    'AFFECTED_BY_SPELL_POWER',
    'AURA',
    'COLLECTIONMANAGER_FILTER_MANA_EVEN',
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
