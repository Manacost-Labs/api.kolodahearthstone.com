// What an unfamiliar column header means, shown on hover and keyboard focus (#239). Keyed by the backend column key.
const hints: Record<string, string> = {
  turns: 'Среднее число ходов за партию.',
  duration_minutes: 'Средняя длительность партии в минутах.',
  climbing_speed:
    'Как быстро игроки поднимаются по рангу на этом архетипе (оценка источника): чем больше, тем быстрее.',
  winrate: 'Доля побед среди сыгранных партий.',
  win_rate: 'Доля побед среди сыгранных партий.',
  popularity: 'Доля игр, в которых встречается эта запись.',
  pick_rate: 'Как часто карту выбирают из предложенных трёх.',
  drawn_winrate: 'Винрейт партий, в которых карту добрали.',
  mulligan_winrate: 'Винрейт партий, в которых карту оставили после муллигана.',
  opening_hand_winrate: 'Винрейт партий, в которых карта была в стартовой руке.',
  deck_winrate: 'Винрейт колод, в которых есть карта.',
  deck_popularity: 'Доля колод, в которых есть карта.',
  keep_percentage: 'Доля партий, в которых карту оставили в стартовой руке.',
  tier: 'Уровень силы: S — лучшие, дальше A, B, C, D.',
  avg_placement: 'Среднее место в партиях Полей сражений: чем меньше, тем лучше.',
  tavern_tier: 'Уровень таверны, на котором существо появляется в магазине.',
  pct_of_class: 'Какую часть игроков этого класса составляет архетип.',
  pct_of_total: 'Какую часть всех игр составляет архетип.',
  top_deck_win_rate: 'Винрейт самой успешной сборки архетипа.',
  pct_7_plus: 'Доля драфтов Арены, закончившихся семью победами и больше.',
  num_drafts: 'Сколько драфтов Арены сыграно с этой записью.',
  deck_count: 'Сколько сборок найдено для архетипа.',
  p95_ms: 'Время, дольше которого длится лишь каждый двадцатый запрос.',
  dbf: 'Числовой номер карты в базе Hearthstone.',
  dbf_id: 'Числовой номер карты в базе Hearthstone.',
  dbfid: 'Числовой номер карты в базе Hearthstone.',
};

/** Explanation of a column, or undefined when the header speaks for itself. */
export const columnHint = (key: string): string | undefined =>
  Object.hasOwn(hints, key)
    ? hints[key]
    : Object.hasOwn(hints, key.toLowerCase())
      ? hints[key.toLowerCase()]
      : undefined;
