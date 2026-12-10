"""Archetype name normalization, fallback labels, automatic Russian naming, and matching.

Canonical Python engine powering ``/translate/archetype`` across the Manacost Labs
ecosystem (HearthPulse, archetype.manacost.app, Deckview, kolodahs.ru, WordPress,
and other consumers). Rules match HearthPulse's ``constructedArchetypes`` contract.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

# Class words at the end of an HSGuru name, longest first.
CLASS_WORDS: tuple[tuple[str, str, str], ...] = (
    ("demon hunter", "demonhunter", "Охотник на демонов"),
    ("death knight", "deathknight", "Рыцарь смерти"),
    ("deathknight", "deathknight", "Рыцарь смерти"),
    ("demonhunter", "demonhunter", "Охотник на демонов"),
    ("dh", "demonhunter", "Охотник на демонов"),
    ("dk", "deathknight", "Рыцарь смерти"),
    ("priest", "priest", "Жрец"),
    ("warlock", "warlock", "Чернокнижник"),
    ("shaman", "shaman", "Шаман"),
    ("rogue", "rogue", "Разбойник"),
    ("warrior", "warrior", "Воин"),
    ("druid", "druid", "Друид"),
    ("hunter", "hunter", "Охотник"),
    ("mage", "mage", "Маг"),
    ("paladin", "paladin", "Паладин"),
)

CLASS_LABELS: dict[str, str] = {
    "demonhunter": "Охотник на демонов",
    "deathknight": "Рыцарь смерти",
    "druid": "Друид",
    "hunter": "Охотник",
    "mage": "Маг",
    "paladin": "Паладин",
    "priest": "Жрец",
    "rogue": "Разбойник",
    "shaman": "Шаман",
    "warlock": "Чернокнижник",
    "warrior": "Воин",
}

FUSED_CLASS: tuple[tuple[re.Pattern[str], str, str], ...] = (
    (re.compile(r"^(.+?)-?lock$"), "warlock", "Чернокнижник"),
    (re.compile(r"^(.+?)adin$"), "paladin", "Паладин"),
)

FUSED_NAMES: dict[str, tuple[str, str]] = {
    "zoolock": ("warlock", "Зоолок"),
}

MAX_PHRASE = 3

ARCHETYPE_WORD_ALIASES: dict[str, str] = {
    "troublemaker": "two-bit",
    "two": "two-bit",
    "aya": "ayaya",
    "stealth": "sneaky",
    "demonhunter": "dh",
    "deathknight": "dk",
}

_CLASS_PHRASES: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"\bdemon hunter\b"), "dh"),
    (re.compile(r"\bdeath knight\b"), "dk"),
)

_WHITESPACE_RE = re.compile(r"\s+")
_APOSTROPHES_RE = re.compile(r"[’`]")
_LATIN_RE = re.compile(r"[A-Za-z]")
_SUFFIX_PREPOSITION_RE = re.compile(r"^(?:на|с|со|без) ")
_WITH_PHRASE_RE = re.compile(r"^(?:с|со|без) ")
_QUALIFIER_TRIM = " \t\n\r-–—:·,"

# Built-in fallback Russian labels (layer above blizzcore, below manual rows).
ARCHETYPE_FALLBACK_LABELS: dict[str, str] = {
    "Ace Hunter": "Эйс Охотник",
    "Aggro Paladin": "Агро Паладин",
    "Animancer Warlock": "Анимант Чернокнижник",
    "Ashamane Rogue": "Ашамейн Разбойник",
    "Aura Paladin": "Аура Паладин",
    "Ayaya Rogue": "Айя Разбойник",
    "Azshara Druid": "Азшара Друид",
    "Blood Warrior": "Кровавый Воин",
    "Briarspawn Warrior": "Шипорожденный Воин",
    "Broxigar DH": "Броксигар Охотник на демонов",
    "Burn Mage": "Маг на прямом уроне",
    "Burn Rogue": "Разбойник на прямом уроне",
    "Burn Warrior": "Воин на прямом уроне",
    "Chef Druid": "Шеф-повар Друид",
    "Companion Hunter": "Компаньон Охотник",
    "Control Priest": "Контроль Жрец",
    "Dino Egglock": "Дино Кхелос Чернокнижник",
    "Divergence Warlock": "Чернокнижник с Расхождением",
    "Dragon Druid": "Друид на драконах",
    "Dragon Hunter": "Охотник на драконах",
    "Dragon Warrior": "Воин на драконах",
    "Dude Paladin": "Токен Паладин",
    "Egg Paladin": "Кхелос Паладин",
    "Egg Warrior": "Кхелос Воин",
    "Egglock": "Кхелос Чернокнижник",
    "Elemental Mage": "Элементаль Маг",
    "Elwynn Boar Warlock": "Чернокнижник на Эльвинских вепрях",
    "End of Turnadin": "Ноздорму Паладин",
    "Enrage Warrior": "Воин на исступлении",
    "Face Hunter": "Фейс Охотник",
    "Frost DK": "Рыцарь смерти Льда",
    "Glacial Shaman": "Ледяной Шаман",
    "Gladiator Warrior": "Гладиатор Воин",
    "Hand Warlock": "Чернокнижник на большой руке",
    "Harold DH": "Охотник на демонов на возвещении",
    "Harold DK": "Рыцарь смерти на возвещении",
    "Harold Egglock": "Кхелос Чернокнижник на возвещении",
    "Harold Rogue": "Разбойник на возвещении",
    "Harold Shaman": "Шаман на возвещении",
    "Harold Warrior": "Воин на возвещении",
    "Herald DH": "Охотник на демонов на возвещении",
    "Herald DK": "Рыцарь смерти на возвещении",
    "Herald DeathKnight": "Рыцарь смерти на возвещении",
    "Herald Egg Warlock": "Кхелос Чернокнижник на возвещении",
    "Herald Rogue": "Разбойник на возвещении",
    "Herald Shaman": "Шаман на возвещении",
    "Herald Warrior": "Воин на возвещении",
    "Hostage Druid": "Заложник Друид",
    "Imbue Paladin": "Паладин на силе героя",
    "Imbue Priest": "Жрец на силе героя",
    "Imbue Rogue": "Разбойник на силе героя",
    "Insanity Warlock": "Чернокнижник с Ползучим безумием",
    "Krona Druid": "Крона Друид",
    "Leyline Mage": "Маг на силовых линиях",
    "Manastorm Mage": "Маг с Бурей маны",
    "Merithra Druid": "Меритра Друид",
    "Mug Shaman": "Граб'Зи Шаман без существ",
    "No Hand Hunter": "Охотник без руки",
    "No Minion DH": "Спелл Охотник на демонов",
    "Pain Warlock": "Чернокнижник на самоуроне",
    "Pure Paladin": "Чистый Паладин",
    "Quest DH": "Квест Охотник на демонов",
    "Quest Druid": "Квест Друид",
    "Quest Hunter": "Квест Охотник",
    "Quest Mage": "Квест Маг",
    "Quest Rogue": "Квест Разбойник",
    "Quest Shaman": "Квест Шаман",
    "Quest Warrior": "Квест Воин",
    "Rafaam Warlock": "Рафаам Чернокнижник",
    "Rafaamlock": "Рафаам Чернокнижник",
    "Renathal Big Warlock": "Ренатал Большой Чернокнижник",
    "Renathal Reno Tick Tock Egg Warlock": "Ренатал Рено Тик-Так Кхелос Чернокнижник",
    "Renathal Reno Tick Tock Warlock": "Ренатал Рено Тик-Так Чернокнижник",
    "Renathal Tick Tock Warlock": "Ренатал Тик-Так Чернокнижник",
    "Seed Warlock": "Квестлайн Чернокнижник",
    "Soothsayer Priest": "Предсказатель Жрец",
    "Thief Priest": "Жрец на воровстве",
    "Token Druid": "Токен Друид",
    "Two Rogue": "Двухбитный Разбойник",
    "Unholy DK": "Нечестивый Рыцарь смерти",
    "Unholy DeathKnight": "Нечестивый Рыцарь смерти",
    "Vanessa Rogue": "Ванесса Разбойник",
    "Void DemonHunter": "Охотник на демонов Бездны",
    "Wallow Warlock": "Иводрев Чернокнижник",
    "Zee Shaman": "Граб'Зи Шаман",
    # BlizzCore labels that transliterate or name the wrong card or class.
    "arcane mage": "Маг на тайной магии",
    "beast hunter": "Охотник на зверях",
    "big shaman": "Большой Шаман",
    "cliff dive dh": "Охотник на демонов с Прыжком с обрыва",
    "deathrattle dh": "Охотник на демонов на предсмертных хрипах",
    "Discard Warlock": "Чернокнижник на сбросе",
    "discolock": "Чернокнижник на сбросе",
    "herenn dk": "Геренн Рыцарь смерти",
    "Painlock": "Чернокнижник на самоуроне",
    "ravenous cliff dive dh": "Охотник на демонов с Прыжком с обрыва и Сквернохотницей",
    "Renathal Reno Dragon Druid": "Ренатал Рено Друид на драконах",
    "Renathal Reno Thief Priest": "Ренатал Рено Жрец на воровстве",
    "Tick Tock Warlock": "Тик-Так Чернокнижник",
    "Unholy Death Knight": "Рыцарь смерти Нечестивости",
    "Velarok Rogue": "Веларок Разбойник",
    "xl demon boarlock": "Ренатал Чернокнижник на демонах и Элвиннских вепрях",
    "XL Dragon Druid": "Ренатал Друид на драконах",
    "XL Exodia Mage": "Ренатал Экзодия Маг",
    "xl hl big spell mage": "Ренатал Хайландер Маг на больших заклинаниях",
    "xl hl dragon druid": "Ренатал Хайландер Друид на драконах",
    "xl hl hostage mage": "Ренатал Хайландер Заложник Маг",
    "xl hl thief priest": "Ренатал Хайландер Жрец на воровстве",
    "XL HL Tick Tock Warlock": "Ренатал Хайландер Тик-Так Чернокнижник",
    "xl hostage mage": "Ренатал Заложник Маг",
    "XL Orb Hostage Mage": "Ренатал Заложник Маг со Сферой власти",
    "zarimi priest": "Зарими Жрец",
}


def _p(value: str) -> dict[str, str]:
    return {"p": value}


def _s(value: str) -> dict[str, str]:
    return {"s": value}


def _q(value: str) -> dict[str, str]:
    return {"q": value}


ARCHETYPE_TERMS: dict[str, dict[str, str]] = {
    # HSGuru tags: 40-card Renathal lists, singleton lists, quest expansions.
    "xl": _p("Ренатал"),
    "renathal": _p("Ренатал"),
    "hl": _p("Хайландер"),
    "highlander": _p("Хайландер"),
    "higlander": _p("Хайландер"),
    "std": _q("из Стандарта"),
    "lc": _q("Затерянный город"),
    "jtu": _q("Ун'Горо"),
    "sou": _q("Ульдум"),
    "att": _q("AtT"),
    "uu": _q("UU"),
    "bb": _q("BB"),
    "ff": _q("FF"),
    "bf": _q("BF"),
    "fu": _q("FU"),
    "bbu": _q("BBU"),
    "bbf": _q("BBF"),
    "bu": _q("BU"),
    "lpg": _q("LPG"),
    "ffu": _q("FFU"),
    "ffb": _q("FFB"),
    "fff": _q("FFF"),
    "uuu": _q("UUU"),
    "uuf": _q("UUF"),
    "dmh": _q("DMH"),
    "uub": _q("UUB"),
    "bbb": _q("BBB"),
    "cta": _s("с Призывом к оружию"),
    "call to arms": _s("с Призывом к оружию"),
    "6 7": _q("6–7"),
    "other": _p("Прочий"),
    "otk": _p("ОТК"),
    # Plans and jargon.
    "quest": _p("Квест"),
    "questline": _p("Квестлайн"),
    "seed": _p("Квестлайн"),
    "aggro": _p("Агро"),
    "control": _p("Контроль"),
    "combo": _p("Комбо"),
    "midrange": _p("Мидрейндж"),
    "mid": _p("Мидрейндж"),
    "tempo": _p("Темпо"),
    "hybrid": _p("Гибрид"),
    "token": _p("Токен"),
    "dude": _p("Токен"),
    "mill": _p("Милл"),
    "miracle": _p("Миракл"),
    "fatigue": _p("Фатиг"),
    "spell": _p("Спелл"),
    "spell damage": _p("СПД"),
    "big spell": _s("на больших заклинаниях"),
    "small spell": _s("на малых заклинаниях"),
    "big": _p("Большой"),
    "small": _p("Малый"),
    "handbuff": _p("Хэндбафф"),
    "buff": _p("Бафф"),
    "secret": _p("Секрет"),
    "face": _p("Фейс"),
    "burn": _s("на прямом уроне"),
    "exodia": _p("Экзодия"),
    "menagerie": _p("Зверинец"),
    "cube": _p("Куб"),
    "wheel": _s("с Колесом Смерти"),
    "excavate": _s("на раскопке"),
    "mining": _s("на раскопке"),
    "overheal": _s("на сверхисцелении"),
    "burgle": _s("на воровстве"),
    "cutlass": _s("с Призрачной саблей"),
    "clone": _s("на копиях"),
    "copy": _s("на копиях"),
    "cycle": _s("на цикле"),
    "discard": _s("на сбросе"),
    "deckless": _s("без колоды"),
    "no minion": _s("без существ"),
    "no hand": _s("без руки"),
    "even": _p("Четный"),
    "odd": _p("Нечетный"),
    "pure": _p("Чистый"),
    "rainbow": _p("Радужный"),
    "aura": _p("Аура"),
    "libram": _s("на манускриптах"),
    "armor": _s("на броне"),
    "attack": _s("на атаке"),
    "weapon": _s("на оружии"),
    "location": _s("на областях"),
    "deathrattle": _s("на предсмертных хрипах"),
    "taunt": _s("на провокациях"),
    "rush": _s("на натиске"),
    "discover": _s("на раскопке"),
    "heal": _s("на лечении"),
    "imbue": _s("на силе героя"),
    "harold": _s("на возвещении"),
    "herald": _s("на возвещении"),
    "thief": _s("на воровстве"),
    "corpse": _s("на трупах"),
    "plague": _s("на чуме"),
    "leech": _s("на пиявках"),
    "wisp": _s("на огоньках"),
    "golem": _s("на големах"),
    "giant": _s("на великанах"),
    "imp": _s("на бесах"),
    "blood": _s("Крови"),
    "frost": _s("Льда"),
    "unholy": _s("Нечестивости"),
    "shadow": _s("Тьмы"),
    "holy": _s("на заклинаниях Света"),
    "arcane": _s("на тайной магии"),
    "fel": _s("на Скверне"),
    "sneaky": _s("на скрытности"),
    "stealth": _s("на скрытности"),
    "outcast": _s("на изгое"),
    "alignment": _s("на выравнивании"),
    "insanity": _s("с Ползучим безумием"),
    "masochist": _s("на самоуроне"),
    "end of turn": _s("на конце хода"),
    "spell school": _s("на школах магии"),
    # Tribes.
    "dragon": _s("на драконах"),
    "beast": _s("на зверях"),
    "pirate": _s("на пиратах"),
    "mech": _s("на механизмах"),
    "demon": _s("на демонах"),
    "elemental": _s("на элементалях"),
    "murloc": _s("на мурлоках"),
    "naga": _s("на нагах"),
    "undead": _s("на нежити"),
    "quilboar": _s("на свинобразах"),
    "treant": _s("на древнях"),
    "totem": _s("на тотемах"),
    "egg": _p("Кхелос"),
    "boar": _s("на Элвиннских вепрях"),
    "elwynn boar": _s("на Элвиннских вепрях"),
    # Cards & heroes.
    "hooktusk": _p("Кривоклык"),
    "fyrakk": _p("Фиракк"),
    "kologarn": _p("Кологарн"),
    "kil'jaeden": _p("Кил'джеден"),
    "shudderblock": _p("Дрыжеблок"),
    "zilliax": _p("Зиллиакс"),
    "terran": _p("Терран"),
    "sargeras": _p("Саргерас"),
    "sonya": _p("Соня"),
    "skyla": _p("Скайла"),
    "incindius": _p("Инсиндрий"),
    "marin": _p("Марин"),
    "tsunami": _p("Цунами"),
    "concierge": _p("Консьерж"),
    "lamplighter": _p("Фонарщик"),
    "rheastrasza": _p("Реастраза"),
    "rhea": _p("Реастраза"),
    "symphony": _s("с Симфонией грехов"),
    "thaddius": _p("Таддиус"),
    "wishing well": _s("на желаниях"),
    "c'thun": _p("К'тун"),
    "n'zoth": _p("Н'зот"),
    "y'shaarj": _p("И'Шарадж"),
    "yogg": _p("Йогг-Сарон"),
    "mecha'thun": _p("Меха-К'тун"),
    "ammunae": _p("Аммунаэ"),
    "deios": _p("Дейос"),
    "tyrande": _p("Тиранда"),
    "medivh": _p("Медив"),
    "morchie": _p("Морхи"),
    "neptulon": _p("Нептулон"),
    "magmaw": _p("Магмарь"),
    "zuramat": _p("Зурамат"),
    "thal'ena": _p("Тал'ена"),
    "mug": {"p": "Граб'Зи", "s": "без существ"},
    "zee": _p("Граб'Зи"),
    "mug'zee": _p("Граб'Зи"),
    "velarok": _p("Веларок"),
    "lynessa": _p("Линесса"),
    "rivendare": _p("Ривендер"),
    "odyn": _p("Один"),
    "murozond": _p("Дорнозму"),
    "therazane": _p("Теразан"),
    "krona": _p("Крона"),
    "kingsbane": _s("с Погибелью Королей"),
    "il'gynoth": _p("Ил'гинот"),
    "wallow": _p("Иводрев"),
    "stego": _p("Стегодон"),
    "gaia": _p("Гея"),
    "quasar": _p("Квазар"),
    "toki": _p("Токи"),
    "raza": _p("Раза"),
    "aviana": _p("Авиана"),
    "ysera": _p("Изера"),
    "ysondre": _p("Исондра"),
    "maiev": _p("Майев"),
    "garona": _p("Гарона"),
    "sif": _p("Сиф"),
    "godfrey": _p("Годфри"),
    "octosari": _p("Октосари"),
    "hagatha": _p("Хагата"),
    "maestra": _p("Маэстро"),
    "colifero": _p("Колиферо"),
    "owlonius": _p("Совухоний"),
    "bwonsamdi": _p("Бвонсамди"),
    "bwomsamdi": _p("Бвонсамди"),
    "shudderwock": _p("Дрыжеглот"),
    "shudder": _p("Дрыжеглот"),
    "barnes": _p("Барнс"),
    "malygos": _p("Малигос"),
    "whizbang": _p("Чудастер"),
    "splendiferous": _p("Чудастер"),
    "elise": _p("Элиза"),
    "broxigar": _p("Броксигар"),
    "blobxigar": _p("Броксигар"),
    "reno": _p("Рено"),
    "togwaggle": _p("Вихлепых"),
    "tog": _p("Вихлепых"),
    "miner togwaggle": _p("Вихлепых"),
    "arkwing": _p("Каронитовый"),
    "swiftscale": _p("Рептилоид"),
    "linecracker": _p("Пробойник"),
    "ashamane": _p("Пеплошкурая"),
    "vanessa": _p("Ванесса"),
    "aya": _p("Айя"),
    "ayaya": _p("Айя"),
    "nazmani": _p("Назмани"),
    "ohn'ahra": _p("Он'ара"),
    "alex": _p("Алекстраза"),
    "loh-cky": _p("Ло"),
    "loh": _p("Ло"),
    "divergence": _s("с Расхождением"),
    "impfernal": _p("Бес-инфернал"),
    "securitybot": _p("Охранобот"),
    "igneous": _p("Магмоед"),
    "tick tock": _p("Тик-Так"),
    "infinity": _s("с Бесконечностью"),
    "protoss": _p("Протосс"),
    "zerg": _p("Зерг"),
    "starship": _p("Звездолет"),
    "chad": _p("Таддиус"),
    "leoroxx": _p("Леорокс"),
    "herenn": _p("Геренн"),
    "dungar": _p("Дунгар"),
    "hostage": _p("Заложник"),
    "zarimi": _p("Зарими"),
    "merithra": _p("Меритра"),
    "vyranoth": _p("Виранот"),
    "ursol": _p("Урсол"),
    "moragg": _p("Морагг"),
    "alara'shi": _p("Алара'ши"),
    "two-bit": _p("Смутьян"),
    "two": _p("Смутьян"),
    "champions": _p("Защитники"),
    "troublemaker": _p("Смутьян"),
    "azalina": _p("Азалина"),
    "coin": _s("на монетках"),
    "hand buff": _p("Хэндбафф"),
    "ramp": _p("Рамп"),
    "alexstrasza": _p("Алекстраза"),
    "lo'gosh": _p("Ло'гош"),
    "logosh": _p("Ло'гош"),
    "finja": _p("Мурлиндзя"),
    "soothsayer": _p("Гадалка"),
    "murmur": _p("Рокотун"),
    "sul'thraze": _p("Суль'траз"),
    "manastorm": _s("с Бурей маны"),
    "summoner": _p("Тамсин"),
    "leyline": _s("на силовых линиях"),
    "astral": _p("Астрал"),
    "asteroid": _p("Астероид"),
    "animancer": _p("Анимант"),
    "gladiator": _p("Гладиатор"),
    "warsong": _s("с Погонщицей Песни Войны"),
    "chef": _p("Шеф-повар"),
    "chef nomi": _p("Шеф-повар"),
    "wilted": _s("с Увядшей тенью"),
    "ravenous": _s("с Прожорливой сквернохотницей"),
    "cliff dive": _s("с Прыжком с обрыва"),
    "huddle up": _p("Рамп"),
    "hydration": _s("на провокациях"),
    "two coins": _p("Смутьян"),
    "contraband": _s("на контрабанде"),
    "tripwire": _s("на растяжках"),
    "relic": _s("на реликвиях"),
    "star grazer": _p("Звездный"),
    "astral communion": _p("Астрал"),
    "peddler": _s("на предсмертных хрипах"),
    "switcheroo": _s("с Подменой"),
    "tentacle": _s("со щупальцами"),
    "orb": _s("со Сферой власти"),
    "kingslayer": _s("с Убийцей королей"),
    "divine spirit": _p("Спелл"),
    "bacon and eggs": _p("Кхелос"),
    "dino": _p("Динопират"),
    "tol'vir": _p("Тол'вир"),
    "ashtongue": _p("Пеплоуст"),
    "automaton": _p("Автоматон"),
    "drake": _p("Драконий"),
    "old murk-eye": _p("Мрачноглаз"),
    "cute": _s("с Симпатичной куклой"),
    "capriodi": _p("Каприоди"),
    "copium": _p("Контроль"),
    "impformant": _p("Бес-информатор"),
    "alternate reality": _s("с Альтернативной реальностью"),
    "drilling": _s("на бурении"),
    "mine": _s("на шахте"),
    "rez": _s("на воскрешении"),
    "garrote": _s("с Гарротой"),
    "archmage": _p("Чистый"),
    "sanctum": _p("Святилище"),
    "mother": _p("Мать выводка"),
    "dark": _s("на темных дарах"),
    "dark gift": _s("на темных дарах"),
    "gift": _s("на темных дарах"),
    "well": _s("на желаниях"),
    "roll": _p("Рок-н-ролл"),
    "'n' roll": _p("Рок-н-ролл"),
    "'n'": _p("Рок-н-ролл"),
    "shark": _p("Акулий"),
    "beetle": _s("на жуках"),
    "amalgam": _p("Слияние"),
    "prepared": _s("на подготовке"),
    "rock": _p("Рок-н-ролл"),
    "damage": _p("СПД"),
    "turnadin": _p("Ноздорму"),
    "sludge": _s("на слизи"),
    "void": _s("Бездны"),
    "void soul": _s("Бездны"),
    "soul": _s("на душах"),
    "shreds": _s("на обрывках"),
    "rafaam": _p("Рафаам"),
    "disco": _s("на сбросе"),
    "pig": _s("с Расхождением"),
    "freeze": _s("на заморозке"),
    "owl": _s("на совах"),
    "azshara": _p("Азшара"),
    "floppy": _s("с Мягкой гидрой"),
    "ogre": _p("Огр"),
    "auctioneer": _p("Аукционистка"),
    "miner": _p("Рудокоп"),
    "blaze": _p("Пылающий"),
    "old": _q("старый список"),
    "zoo": _p("Зоо"),
    "briarspawn": _p("Шипорожденный"),
    "enrage": _s("на исступлении"),
    "hand": _s("на большой руке"),
    "companion": _p("Компаньон"),
    "communion": _p("Астрал"),
    "patron": _s("с завсегдатаями"),
    "curse": _s("на проклятиях"),
    "pain": _s("на самоуроне"),
}


def clean_name(value: str) -> str:
    return _WHITESPACE_RE.sub(" ", str(value or "").strip())


def archetype_translation_key(name: str) -> str:
    return clean_name(name).lower()


def archetype_ru_key(name: str) -> str:
    return clean_name(name).lower()


def latin_words(label: str) -> list[str]:
    return [word for word in clean_name(label).split(" ") if word and _LATIN_RE.search(word)]


def archetype_fallback_translations() -> dict[str, str]:
    return {
        archetype_translation_key(name): label
        for name, label in ARCHETYPE_FALLBACK_LABELS.items()
    }


FALLBACK_MAP: dict[str, str] = archetype_fallback_translations()


def _words(name: str) -> list[str]:
    normalized = _APOSTROPHES_RE.sub("'", clean_name(name)).lower()
    return [token for token in normalized.split(" ") if token]


def archetype_identity(name: str) -> str:
    """Fold spellings of one archetype: case, apostrophes, word order, DH/DK, aliases."""
    text = _APOSTROPHES_RE.sub("'", clean_name(name)).lower()
    for pattern, short in _CLASS_PHRASES:
        text = pattern.sub(short, text)
    tokens = [
        ARCHETYPE_WORD_ALIASES.get(word, word)
        for word in text.split(" ")
        if word
    ]
    return " ".join(sorted(tokens))


def archetype_class(name_en: str) -> str | None:
    tokens = _words(name_en)
    if not tokens:
        return None
    for english, class_id, _russian in CLASS_WORDS:
        parts = english.split(" ")
        if len(tokens) >= len(parts) and tokens[-len(parts) :] == parts:
            return class_id
    last = tokens[-1]
    if last in FUSED_NAMES:
        return FUSED_NAMES[last][0]
    for pattern, class_id, _russian in FUSED_CLASS:
        if pattern.match(last):
            return class_id
    return None


@dataclass(frozen=True)
class ArchetypeTranslationMatch:
    key: str
    label: str
    qualifier: str


@dataclass(frozen=True)
class AutoArchetypeLabel:
    label: str
    unknown: tuple[str, ...]


def _split_class(tokens: list[str]) -> tuple[list[str], str | None, bool]:
    for english, _class_id, russian in CLASS_WORDS:
        parts = english.split(" ")
        size = len(parts)
        if len(tokens) >= size and tokens[-size:] == parts:
            return tokens[:-size], russian, False
    last = tokens[-1] if tokens else ""
    if last in FUSED_NAMES:
        return tokens[:-1], FUSED_NAMES[last][1], False
    for pattern, _class_id, russian in FUSED_CLASS:
        match = pattern.match(last)
        if match:
            return [*tokens[:-1], match.group(1).rstrip("-")], russian, True
    return tokens, None, False


def _join_suffixes(suffixes: list[str]) -> str:
    on = [value[3:] for value in suffixes if value.startswith("на ")]
    genitive = [value for value in suffixes if not _SUFFIX_PREPOSITION_RE.match(value)]
    with_phrases = [value for value in suffixes if _WITH_PHRASE_RE.match(value)]
    if len(on) > 1:
        joined = f"на {', '.join(on[:-1])} и {on[-1]}"
    elif len(on) == 1:
        joined = f"на {on[0]}"
    else:
        joined = ""
    return " ".join(part for part in [*genitive, joined, *with_phrases] if part)


def _singular_candidate(phrase: str) -> str | None:
    if " " in phrase or len(phrase) < 4:
        return None
    if phrase.endswith("ies") and len(phrase) >= 5:
        return f"{phrase[:-3]}y"
    if len(phrase) >= 5 and phrase.endswith(("shes", "ches", "xes", "zes", "sses")):
        return phrase[:-2]
    if phrase.endswith("s") and not phrase.endswith("ss"):
        return phrase[:-1]
    return None


def _lookup_curated_term(phrase: str) -> Mapping[str, str] | None:
    hit = ARCHETYPE_TERMS.get(phrase)
    if hit:
        return hit
    singular = _singular_candidate(phrase)
    if singular:
        return ARCHETYPE_TERMS.get(singular)
    return None


def auto_archetype_label(
    name: str,
    *,
    term_resolver: Callable[[str], Mapping[str, str] | None] | None = None,
) -> AutoArchetypeLabel | None:
    tokens = _words(name)
    if not tokens:
        return None
    rest, class_name, fused_stem = _split_class(tokens)
    if not class_name:
        return None
    originals = clean_name(name).split(" ")
    prefix: list[str] = []
    suffix: list[str] = []
    qualifier: list[str] = []
    unknown: list[str] = []
    index = 0
    while index < len(rest):
        size = min(MAX_PHRASE, len(rest) - index)
        matched_size = 0
        while size > 0:
            phrase = " ".join(rest[index : index + size])
            term = _lookup_curated_term(phrase)
            if term is None and term_resolver is not None:
                term = term_resolver(phrase)
                if term is None:
                    singular = _singular_candidate(phrase)
                    if singular:
                        term = term_resolver(singular)
            if term:
                for bucket, key in ((prefix, "p"), (suffix, "s"), (qualifier, "q")):
                    value = term.get(key)
                    if value and value not in bucket:
                        bucket.append(value)
                matched_size = size
                break
            size -= 1
        if matched_size == 0:
            raw_orig = originals[index] if index < len(originals) else rest[index]
            if fused_stem and index == len(rest) - 1:
                original = raw_orig[: len(rest[index])]
            else:
                original = raw_orig
            unknown.append(original)
            prefix.append(original)
            matched_size = 1
        index += matched_size
    if class_name == "Охотник на демонов" and "на демонах" in suffix:
        suffix.remove("на демонах")
        prefix.insert(0, "Демонический")
    joined_suffix = _join_suffixes(suffix)
    head = " ".join(part for part in [*prefix, class_name, joined_suffix] if part)
    label = f"{head} ({', '.join(qualifier)})" if qualifier else head
    return AutoArchetypeLabel(label=label, unknown=tuple(unknown))


def auto_label_fields(
    name: str,
    *,
    term_resolver: Callable[[str], Mapping[str, str] | None] | None = None,
) -> dict[str, Any]:
    auto = auto_archetype_label(name, term_resolver=term_resolver)
    if not auto:
        return {}
    return {"autoLabel": auto.label, "autoComplete": len(auto.unknown) == 0}


def match_archetype_translation(
    name: str,
    translations: Mapping[str, str],
) -> ArchetypeTranslationMatch | None:
    normalized_name = archetype_translation_key(name)
    if not normalized_name:
        return None
    if normalized_name in translations:
        exact_label = str(translations[normalized_name] or "").strip()
        if exact_label:
            return ArchetypeTranslationMatch(
                key=normalized_name, label=exact_label, qualifier=""
            )
    best_key = ""
    best_label = ""
    for raw_key, raw_label in translations.items():
        key = archetype_translation_key(raw_key)
        label = str(raw_label or "").strip()
        if not key or not label:
            continue
        if key == normalized_name:
            return ArchetypeTranslationMatch(key=key, label=label, qualifier="")
        if key in normalized_name and len(key) > len(best_key):
            best_key = key
            best_label = label
    if not best_key:
        return None
    trimmed = clean_name(name)
    start = normalized_name.index(best_key)
    qualifier = clean_name(f"{trimmed[:start]} {trimmed[start + len(best_key) :]}").strip(
        _QUALIFIER_TRIM
    )
    return ArchetypeTranslationMatch(key=best_key, label=best_label, qualifier=qualifier)


def layer_archetype_translations(
    rows: Sequence[Mapping[str, Any]],
) -> dict[str, str]:
    """Layer order: blizzcore < built-in fallback < manual."""
    imported: dict[str, str] = {}
    manual: dict[str, str] = {}
    for row in rows:
        key = archetype_translation_key(str(row.get("name_en") or row.get("nameEn") or ""))
        label = str(row.get("name_ru") or row.get("nameRu") or "").strip()
        if not key or not label:
            continue
        source = str(row.get("source") or "")
        if source == "manual":
            manual[key] = label
        else:
            imported[key] = label
    return {**imported, **FALLBACK_MAP, **manual}


def archetype_label(
    name: str,
    translations: Mapping[str, str],
    *,
    term_resolver: Callable[[str], Mapping[str, str] | None] | None = None,
) -> str:
    match = match_archetype_translation(name, translations)
    if match and not match.qualifier:
        return match.label
    auto = auto_archetype_label(name, term_resolver=term_resolver)
    if auto and not auto.unknown:
        return auto.label
    if match:
        return f"{match.label} ({match.qualifier})"
    return auto.label if auto else name


@dataclass(frozen=True)
class TranslationResult:
    source: str
    translated: str
    match: str  # "exact" | "fallback" | "auto" | "partial" | "none"
    source_type: str  # "manual" | "blizzcore" | "fallback" | "auto" | "none"
    borrowed_from: str | None = None


def translate_archetype_detail(
    name: str,
    *,
    layered_map: Mapping[str, str],
    table_map: Mapping[str, str],
    table_sources: Mapping[str, str],
    table_english: Mapping[str, str],
    mode: str = "layered",
    term_resolver: Callable[[str], Mapping[str, str] | None] | None = None,
) -> TranslationResult:
    cleaned = clean_name(name)
    if not cleaned:
        return TranslationResult(
            source="", translated="", match="none", source_type="none"
        )
    key = archetype_translation_key(cleaned)

    if mode == "table":
        match = match_archetype_translation(cleaned, table_map)
        if match and not match.qualifier:
            return TranslationResult(
                source=cleaned,
                translated=match.label,
                match="exact",
                source_type=table_sources.get(match.key, "manual"),
            )
        if match:
            return TranslationResult(
                source=cleaned,
                translated=f"{match.label} ({match.qualifier})",
                match="partial",
                source_type=table_sources.get(match.key, "manual"),
                borrowed_from=table_english.get(match.key, match.key),
            )
        return TranslationResult(
            source=cleaned, translated=cleaned, match="none", source_type="none"
        )

    # Layered mode (default): manual > fallback > blizzcore > complete auto > partial > partial auto > unchanged.
    if key in table_map and table_sources.get(key) == "manual":
        return TranslationResult(
            source=cleaned,
            translated=table_map[key],
            match="exact",
            source_type="manual",
        )
    if key in FALLBACK_MAP:
        return TranslationResult(
            source=cleaned,
            translated=FALLBACK_MAP[key],
            match="fallback" if key not in table_map else "exact",
            source_type="fallback",
        )
    if key in table_map:
        return TranslationResult(
            source=cleaned,
            translated=table_map[key],
            match="exact",
            source_type=table_sources.get(key, "blizzcore"),
        )

    auto = auto_archetype_label(cleaned, term_resolver=term_resolver)
    if auto and not auto.unknown:
        return TranslationResult(
            source=cleaned,
            translated=auto.label,
            match="auto",
            source_type="auto",
        )

    match = match_archetype_translation(cleaned, layered_map)
    if match:
        borrowed = table_english.get(match.key) or match.key
        if match.key in table_sources and table_sources[match.key] == "manual":
            src_type = "manual"
        elif match.key in FALLBACK_MAP:
            src_type = "fallback"
        elif match.key in table_sources:
            src_type = table_sources[match.key]
        else:
            src_type = "manual"
        if not match.qualifier:
            return TranslationResult(
                source=cleaned,
                translated=match.label,
                match="fallback" if src_type == "fallback" and match.key not in table_map else "exact",
                source_type=src_type,
            )
        return TranslationResult(
            source=cleaned,
            translated=f"{match.label} ({match.qualifier})",
            match="partial",
            source_type=src_type,
            borrowed_from=borrowed,
        )

    if auto:
        return TranslationResult(
            source=cleaned,
            translated=auto.label,
            match="auto",
            source_type="auto",
        )

    return TranslationResult(
        source=cleaned, translated=cleaned, match="none", source_type="none"
    )


def _extends_label(longer: str, label: str) -> bool:
    words = set(longer.lower().split())
    return all(word in words for word in label.lower().split())


def distinct_archetype_labels(
    names: Sequence[str],
    translate: Callable[[str], str],
) -> dict[str, str]:
    unique_names = list(dict.fromkeys(names))
    items = [{"archetype": name, "archetypeLabel": translate(name)} for name in unique_names]
    by_label: dict[str, list[dict[str, str]]] = {}
    for item in items:
        by_label.setdefault(item["archetypeLabel"], []).append(item)
    taken = set(by_label.keys())
    renamed: dict[str, str] = {}
    for label, group in by_label.items():
        identities = {archetype_identity(item["archetype"]) for item in group}
        if len(identities) < 2:
            continue
        kept = min(group, key=lambda x: (len(x["archetype"]), x["archetype"]))
        kept_identity = archetype_identity(kept["archetype"])
        for item in group:
            if archetype_identity(item["archetype"]) == kept_identity:
                continue
            auto = auto_archetype_label(item["archetype"])
            own = (
                auto.label
                if auto
                and not auto.unknown
                and auto.label not in taken
                and _extends_label(auto.label, label)
                else None
            )
            if own:
                taken.add(own)
            renamed[item["archetype"]] = own or f"{label} ({item['archetype']})"
    return {
        item["archetype"]: renamed.get(item["archetype"], item["archetypeLabel"])
        for item in items
    }


def find_duplicate_archetype_labels(
    rows: Sequence[Mapping[str, Any]],
) -> list[dict[str, Any]]:
    groups: dict[str, tuple[str, dict[str, str]]] = {}
    for row in rows:
        label = clean_name(str(row.get("name_ru") or row.get("nameRu") or ""))
        english = clean_name(str(row.get("name_en") or row.get("nameEn") or ""))
        if not label or not english:
            continue
        label_key = archetype_ru_key(label)
        display_label, names_map = groups.get(label_key, (label, {}))
        names_map[archetype_translation_key(english)] = english
        groups[label_key] = (display_label, names_map)

    result: list[dict[str, Any]] = []
    for display_label, names_map in groups.values():
        identities = {archetype_identity(name) for name in names_map.values()}
        if len(identities) > 1:
            result.append(
                {
                    "name_ru": display_label,
                    "names_en": sorted(names_map.values(), key=str.lower),
                }
            )
    result.sort(key=lambda item: item["name_ru"].lower())
    return result
