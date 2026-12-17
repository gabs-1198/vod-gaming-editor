"""Vocabulario especializado de gaming/esports (LoL, Valorant, Deadlock, FPS e MOBA)."""

from __future__ import annotations

import re
import unicodedata

_NON_ALNUM_RE = re.compile(r"[^a-z0-9]")
_EDGE_PUNCT_RE = re.compile(r"^([^\w]*)(.*?)([^\w]*)$", re.UNICODE)


def normalize_token(word: str) -> str:
    """Normaliza palavra para ASCII minusculo alfanumerico sem acentos."""
    decomposed = unicodedata.normalize("NFKD", str(word).strip().lower())
    without_accents = "".join(ch for ch in decomposed if unicodedata.category(ch) != "Mn")
    return _NON_ALNUM_RE.sub("", without_accents)


GENERAL_REACTIONS_SLANG: frozenset[str] = frozenset(
    {
        "insano",
        "impossivel",
        "caraca",
        "nossa",
        "mano",
        "meu",
        "deus",
        "morri",
        "matei",
        "ganhou",
        "ganhamos",
        "oloko",
        "absurdo",
        "cuidado",
        "corre",
        "rapaz",
        "amassou",
        "amassei",
        "solou",
        "solei",
        "carregou",
        "carreguei",
        "tiltou",
        "tiltei",
        "trollou",
        "intou",
        "feedou",
        "diff",
        "gap",
        "goat",
        "broken",
        "quebrado",
        "roubado",
        "apelao",
        "miado",
        "deletei",
        "deletou",
        "explodiu",
        "clipa",
        "clipe",
        "gg",
        "ez",
        "nt",
        "ns",
        "wp",
        "ff",
        "comeback",
        "virada",
        "snowball",
        "epico",
        "bizarro",
        "surreal",
        "sinistro",
        "monstro",
        "lenda",
        "brabo",
        "lendario",
        "mitou",
        "mitada",
        "humilhou",
        "destruiu",
        "outplay",
        "outplayou",
    }
)

FPS_GENERAL_TERMS: frozenset[str] = frozenset(
    {
        "ace",
        "clutch",
        "headshot",
        "hs",
        "onetap",
        "flick",
        "wallbang",
        "prefire",
        "noscope",
        "quickscope",
        "collateral",
        "spray",
        "recoil",
        "strafe",
        "peek",
        "jiggle",
        "widepeek",
        "entry",
        "lurk",
        "lurker",
        "bait",
        "baiter",
        "trade",
        "refrag",
        "retake",
        "postplant",
        "defuse",
        "defusa",
        "defusando",
        "plant",
        "planta",
        "plantando",
        "fake",
        "eco",
        "force",
        "fullbuy",
        "save",
        "rush",
        "rusha",
        "rushando",
        "smoke",
        "smoka",
        "flash",
        "bang",
        "bangado",
        "molly",
        "molotov",
        "nade",
        "pixel",
        "oneway",
        "offangle",
        "crosshair",
        "mira",
        "multikill",
        "double",
        "triple",
        "quadra",
        "killfeed",
        "mvp",
        "flawless",
        "thrifty",
        "aimbot",
        "wallhack",
        "smurf",
        "boost",
        "drop",
        "dropa",
        "rotacao",
        "rotaciona",
        "bombsite",
        "heaven",
        "hell",
        "spota",
        "spotado",
        "igl",
        "execute",
        "antieco",
        "antistrat",
    }
)

VALORANT_TERMS: frozenset[str] = frozenset(
    {
        # Armas
        "vandal",
        "phantom",
        "operator",
        "sheriff",
        "marshal",
        "outlaw",
        "guardian",
        "spectre",
        "judge",
        "bucky",
        "classic",
        "ghost",
        "frenzy",
        "odin",
        "ares",
        "bulldog",
        "stinger",
        "shorty",
        # Mecanicas e ranks
        "spike",
        "ult",
        "ulti",
        "ultou",
        "ultando",
        "orbe",
        "radianita",
        "radiante",
        "imortal",
        "ascendente",
        "duelista",
        "controlador",
        "iniciador",
        "sentinela",
        "recon",
        "drone",
        "torreta",
        "turret",
        "jaula",
        "dash",
        "updraft",
        "satchel",
        "wingman",
        "lockdown",
        "bladestorm",
        "showstopper",
        # Agentes
        "jett",
        "reyna",
        "raze",
        "neon",
        "phoenix",
        "yoru",
        "iso",
        "waylay",
        "omen",
        "brimstone",
        "viper",
        "astra",
        "harbor",
        "clove",
        "sova",
        "breach",
        "skye",
        "kayo",
        "fade",
        "gekko",
        "tejo",
        "killjoy",
        "cypher",
        "sage",
        "chamber",
        "deadlock",
        "vyse",
        # Mapas
        "ascent",
        "bind",
        "haven",
        "split",
        "icebox",
        "breeze",
        "fracture",
        "pearl",
        "lotus",
        "sunset",
        "abyss",
        "corrode",
    }
)

MOBA_GENERAL_TERMS: frozenset[str] = frozenset(
    {
        "moba",
        "pentakill",
        "penta",
        "quadrakill",
        "quadra",
        "triplekill",
        "triple",
        "doublekill",
        "double",
        "firstblood",
        "shutdown",
        "wipe",
        "teamwipe",
        "teamfight",
        "tf",
        "skirmish",
        "gank",
        "ganka",
        "gankando",
        "countergank",
        "roam",
        "roaming",
        "lane",
        "top",
        "mid",
        "bot",
        "jungle",
        "jg",
        "jungler",
        "adc",
        "sup",
        "suporte",
        "carry",
        "hypercarry",
        "tank",
        "bruiser",
        "assassino",
        "mago",
        "minion",
        "creep",
        "farm",
        "farma",
        "farmando",
        "cs",
        "lasthit",
        "wave",
        "freeze",
        "slowpush",
        "fastpush",
        "shove",
        "proxy",
        "split",
        "splitpush",
        "backdoor",
        "dive",
        "diva",
        "divando",
        "towerdive",
        "torre",
        "tower",
        "inibidor",
        "inibe",
        "nexus",
        "ward",
        "warda",
        "pink",
        "visao",
        "facecheck",
        "kite",
        "kiting",
        "caita",
        "caitando",
        "orbwalk",
        "peel",
        "engage",
        "disengage",
        "flank",
        "flanco",
        "pickoff",
        "wombo",
        "combo",
        "cc",
        "stun",
        "root",
        "snare",
        "knockup",
        "silence",
        "taunt",
        "fear",
        "charm",
        "burst",
        "oneshot",
        "dps",
        "sustain",
        "lifesteal",
        "antiheal",
        "shield",
        "cooldown",
        "cd",
        "ultimate",
        "ult",
        "passiva",
        "build",
        "powerspike",
        "scaling",
        "early",
        "midgame",
        "lategame",
        "fed",
        "feedado",
        "feed",
        "feedando",
        "intando",
        "throw",
        "bkb",
        "roshan",
        "aegis",
        "buyback",
        "deny",
        "stack",
        "runa",
    }
)

LOL_TERMS: frozenset[str] = frozenset(
    {
        "lol",
        "league",
        "baron",
        "barao",
        "nashor",
        "drake",
        "dragao",
        "drag",
        "anciao",
        "elder",
        "alma",
        "hextec",
        "quimtec",
        "arauto",
        "herald",
        "larvas",
        "grubs",
        "atakhan",
        "smite",
        "smitou",
        "roubou",
        "steal",
        "baronsteal",
        "flash",
        "flashou",
        "ignite",
        "incendiar",
        "tp",
        "teleporte",
        "exhaust",
        "exaustao",
        "barrier",
        "cleanse",
        "purificar",
        "zhonya",
        "zhonyas",
        "ampulheta",
        "rabadon",
        "trindade",
        "cutelo",
        "botrk",
        "insec",
        "shurima",
        "barricada",
        "plating",
        "invade",
        "invasao",
        "leash",
        "scuttle",
        "aronguejo",
        "raptors",
        "krugs",
        "gromp",
        "challenger",
        "desafiante",
        "graomestre",
        "mestre",
        "esmeralda",
        "soloq",
        "aram",
        # Campeoes populares
        "yasuo",
        "yone",
        "zed",
        "leesin",
        "thresh",
        "ezreal",
        "kaisa",
        "jinx",
        "vayne",
        "draven",
        "ahri",
        "akali",
        "katarina",
        "irelia",
        "riven",
        "fiora",
        "jax",
        "darius",
        "aatrox",
        "sylas",
        "viego",
        "kayn",
        "graves",
        "nidalee",
        "khazix",
        "rengar",
        "ekko",
        "pyke",
        "blitzcrank",
        "nautilus",
        "leona",
        "lulu",
        "yuumi",
    }
)

DEADLOCK_TERMS: frozenset[str] = frozenset(
    {
        "deadlock",
        "souls",
        "almas",
        "deny",
        "denial",
        "negou",
        "secure",
        "urn",
        "urna",
        "midboss",
        "rejuvenator",
        "rejuv",
        "patron",
        "patrono",
        "guardian",
        "guardiao",
        "walker",
        "andarilho",
        "shrine",
        "santuario",
        "zipline",
        "tirolesa",
        "dashjump",
        "walljump",
        "slide",
        "sliding",
        "mantle",
        "parry",
        "aparar",
        "melee",
        "heavymelee",
        "flexslot",
        "boon",
        "sinners",
        "bridgebuff",
        "trooper",
        "vault",
        "veil",
        "teleporter",
        "curse",
        "knockdown",
        "ethereal",
        "warpstone",
        "majesticleap",
        "phantomstrike",
        "unstoppable",
        "refresher",
        "echoshard",
        "leech",
        "siphon",
        "ricochet",
        # Herois
        "abrams",
        "bebop",
        "calico",
        "dynamo",
        "greytalon",
        "talon",
        "haze",
        "holliday",
        "infernus",
        "ivy",
        "kelvin",
        "geist",
        "lash",
        "mcginnis",
        "mirage",
        "krill",
        "paradox",
        "pocket",
        "seven",
        "shiv",
        "sinclair",
        "vindicta",
        "viscous",
        "vyper",
        "warden",
        "wraith",
        "yamato",
        "billy",
        "doorman",
        "drifter",
        "mina",
        "paige",
        "victor",
    }
)

ALL_GAMING_IMPACT_WORDS: frozenset[str] = (
    GENERAL_REACTIONS_SLANG
    | FPS_GENERAL_TERMS
    | VALORANT_TERMS
    | MOBA_GENERAL_TERMS
    | LOL_TERMS
    | DEADLOCK_TERMS
)

_GAME_ALIASES: dict[str, str] = {
    "lol": "lol",
    "league": "lol",
    "leagueoflegends": "lol",
    "valorant": "valorant",
    "val": "valorant",
    "deadlock": "deadlock",
    "fps": "fps",
    "cs": "fps",
    "cs2": "fps",
    "csgo": "fps",
    "apex": "fps",
    "cod": "fps",
    "warzone": "fps",
    "overwatch": "fps",
    "moba": "moba",
    "dota": "moba",
    "dota2": "moba",
}


def resolve_game_family(game: str | None) -> str:
    """Resolve aliases de jogo para uma familia canonica."""
    key = normalize_token(game or "")
    return _GAME_ALIASES.get(key, "generic")


def get_impact_words(game: str | None = None) -> set[str]:
    """Retorna o conjunto de palavras de impacto relevantes para o jogo/genero."""
    family = resolve_game_family(game)
    if family == "lol":
        return set(GENERAL_REACTIONS_SLANG | MOBA_GENERAL_TERMS | LOL_TERMS)
    if family == "valorant":
        return set(GENERAL_REACTIONS_SLANG | FPS_GENERAL_TERMS | VALORANT_TERMS)
    if family == "deadlock":
        return set(GENERAL_REACTIONS_SLANG | FPS_GENERAL_TERMS | MOBA_GENERAL_TERMS | DEADLOCK_TERMS)
    if family == "fps":
        return set(GENERAL_REACTIONS_SLANG | FPS_GENERAL_TERMS | VALORANT_TERMS)
    if family == "moba":
        return set(GENERAL_REACTIONS_SLANG | MOBA_GENERAL_TERMS | LOL_TERMS)
    return set(ALL_GAMING_IMPACT_WORDS)


_WHISPER_PROMPTS: dict[str, str] = {
    "lol": (
        "Gameplay de League of Legends em portugues. Termos comuns: Baron, Nashor, Drake, Dragao, "
        "Arauto, Larvas, Smite, Flash, Ignite, TP, Zhonya, Pentakill, Quadrakill, Triple, "
        "First Blood, Gank, Dive, Splitpush, Teamfight, Ward, Pink, Insec, Yasuo, Yone, Lee Sin, "
        "Thresh, Jinx, Kai'Sa, Ezreal, Sylas, Viego, Challenger, SoloQ, GG."
    ),
    "valorant": (
        "Gameplay de Valorant em portugues. Termos comuns: Ace, Clutch, Headshot, One-tap, Flick, "
        "Wallbang, Vandal, Phantom, Operator, Sheriff, Marshal, Outlaw, Spike, Plant, Defuse, "
        "Retake, Eco, Force, Rush, Smoke, Molly, Bang, Ult, Jett, Reyna, Raze, Omen, Sova, "
        "Killjoy, Cypher, Clove, Chamber, Ascent, Bind, Haven, Split, Lotus."
    ),
    "deadlock": (
        "Gameplay de Deadlock em portugues. Termos comuns: Souls, Almas, Deny, Urna, Midboss, "
        "Rejuvenator, Patron, Guardian, Walker, Shrine, Zipline, Parry, Heavy Melee, Flex Slot, "
        "Abrams, Bebop, Dynamo, Haze, Infernus, Ivy, Kelvin, Lash, Paradox, Pocket, Seven, Shiv, "
        "Vindicta, Viscous, Warden, Wraith, Yamato, Clutch, Ult."
    ),
    "fps": (
        "Gameplay de FPS competitivo em portugues. Termos comuns: Ace, Clutch, Headshot, One-tap, "
        "Flick, Prefire, Wallbang, Noscope, Spray, Recoil, Peek, Entry, Lurk, Trade, Refrag, "
        "Retake, Plant, Defuse, Eco, Force, Save, Rush, Smoke, Flash, Molly, One-way, MVP, GG."
    ),
    "moba": (
        "Gameplay de MOBA em portugues. Termos comuns: Pentakill, Quadrakill, First Blood, "
        "Shutdown, Teamfight, Gank, Roam, Jungle, Mid, Top, Bot, ADC, Suporte, Farm, Wave, "
        "Freeze, Splitpush, Dive, Torre, Inibidor, Nexus, Ward, Kite, Peel, Engage, Burst, "
        "Cooldown, Ult, Roshan, Aegis, Buyback, GG."
    ),
    "generic": (
        "Gameplay competitivo de LoL, Valorant, Deadlock, FPS e MOBA em portugues. Termos comuns: "
        "Ace, Clutch, Pentakill, Headshot, Smite, Baron, Drake, Spike, Vandal, Phantom, Midboss, "
        "Rejuvenator, Zipline, Parry, Gank, Dive, Teamfight, Ward, Ult, Eco, Retake, GG."
    ),
}

_WHISPER_HOTWORDS: dict[str, str] = {
    "lol": (
        "Baron Nashor Drake Arauto Smite Flash Ignite Zhonya Pentakill Quadrakill "
        "Gank Dive Teamfight Ward Insec Yasuo Yone LeeSin Thresh KaiSa Viego Sylas"
    ),
    "valorant": (
        "Ace Clutch Headshot Vandal Phantom Operator Sheriff Outlaw Spike Defuse Retake "
        "Smoke Molly Jett Reyna Raze Omen Sova Killjoy Cypher Clove Chamber Ult"
    ),
    "deadlock": (
        "Deadlock Midboss Rejuvenator Patron Guardian Walker Zipline Parry Souls Deny Urna "
        "Abrams Bebop Haze Infernus Kelvin Lash Paradox Pocket Seven Shiv Vindicta Yamato"
    ),
    "fps": (
        "Ace Clutch Headshot One-tap Flick Prefire Wallbang Noscope Peek Entry Lurk "
        "Trade Refrag Retake Defuse Eco Force Rush Smoke Flash Molly MVP"
    ),
    "moba": (
        "Pentakill Quadrakill Teamfight Gank Dive Splitpush Jungle Farm Wave Freeze "
        "Ward Kite Peel Engage Burst Cooldown Ult Roshan Aegis Nexus"
    ),
    "generic": (
        "Ace Clutch Pentakill Headshot Smite Baron Drake Spike Vandal Phantom "
        "Midboss Rejuvenator Zipline Parry Gank Dive Teamfight Ward Ult GG"
    ),
}


def get_whisper_prompt(game: str | None = None, language: str = "pt") -> str:
    """Retorna initial_prompt conciso (<150 palavras) para melhorar reconhecimento no Whisper."""
    family = resolve_game_family(game)
    base = _WHISPER_PROMPTS.get(family, _WHISPER_PROMPTS["generic"])
    if (language or "pt").strip().lower().startswith("en"):
        return base.replace("em portugues.", "in English.")
    return base


def get_whisper_hotwords(game: str | None = None) -> str:
    """Retorna lista compacta de hotwords para o faster-whisper por jogo/genero."""
    family = resolve_game_family(game)
    return _WHISPER_HOTWORDS.get(family, _WHISPER_HOTWORDS["generic"])


_PHONETIC_COMMON: dict[str, str] = {
    "clutche": "clutch",
    "clatch": "clutch",
    "redshot": "headshot",
    "hedshot": "headshot",
    "pentakil": "pentakill",
    "quadrakil": "quadrakill",
    "triplekil": "triplekill",
    "flique": "flick",
    "preffire": "prefire",
    "ualbang": "wallbang",
    "teamfait": "teamfight",
    "timefait": "teamfight",
}

_PHONETIC_FPS: dict[str, str] = {
    "ismoque": "smoke",
    "esmoque": "smoke",
    "ispaike": "spike",
    "espaike": "spike",
    "difuse": "defuse",
    "difusa": "defusa",
    "difusando": "defusando",
    "riteike": "retake",
    "reteike": "retake",
    "xeref": "Sheriff",
    "xerif": "Sheriff",
    "fantom": "Phantom",
    "vandal": "Vandal",
    "opereitor": "Operator",
}

_PHONETIC_MOBA: dict[str, str] = {
    "esmaite": "smite",
    "ismaite": "smite",
    "esmaitou": "smitou",
    "ismaitou": "smitou",
    "dreique": "drake",
    "dreik": "drake",
    "ganque": "gank",
    "guenque": "gank",
    "gancou": "gankou",
    "guencou": "gankou",
    "uarde": "ward",
    "uarda": "warda",
    "zonias": "Zhonya",
    "zonha": "Zhonya",
    "naxor": "Nashor",
    "baron": "Baron",
    "iesuo": "Yasuo",
    "quaiting": "kiting",
    "caiting": "kiting",
}

_PHONETIC_DEADLOCK: dict[str, str] = {
    "midibos": "midboss",
    "midboss": "midboss",
    "rejuveneitor": "rejuvenator",
    "rejuv": "rejuv",
    "ziplaine": "zipline",
    "ziplayne": "zipline",
    "uoker": "walker",
    "parri": "parry",
    "bebope": "Bebop",
    "abrans": "Abrams",
    "paradoxo": "Paradox",
    "vindcta": "Vindicta",
}


def _get_phonetic_map(family: str) -> dict[str, str]:
    merged = dict(_PHONETIC_COMMON)
    if family in ("valorant", "fps"):
        merged.update(_PHONETIC_FPS)
    elif family in ("lol", "moba"):
        merged.update(_PHONETIC_MOBA)
    elif family == "deadlock":
        merged.update(_PHONETIC_FPS)
        merged.update(_PHONETIC_MOBA)
        merged.update(_PHONETIC_DEADLOCK)
    else:
        merged.update(_PHONETIC_FPS)
        merged.update(_PHONETIC_MOBA)
        merged.update(_PHONETIC_DEADLOCK)
    return merged


def normalize_gaming_words(words: list[dict], game: str | None = None) -> list[dict]:
    """Corrige erros foneticos comuns do Whisper preservando pontuacao e timestamps."""
    family = resolve_game_family(game)
    phonetic_map = _get_phonetic_map(family)
    normalized: list[dict] = []

    for w in words:
        raw_word = str(w.get("word") or "")
        match = _EDGE_PUNCT_RE.match(raw_word)
        if match:
            lead, core, trail = match.groups()
        else:
            lead, core, trail = "", raw_word, ""

        key = normalize_token(core)
        replacement = phonetic_map.get(key)
        new_word = f"{lead}{replacement}{trail}" if replacement else raw_word

        item = dict(w)
        item["word"] = new_word
        normalized.append(item)
    return normalized
