"""
Prompt-to-Edit: what a request says in words nobody can read two ways,
recognised without the model.

``recognised_options``: the options a request names plainly ("formato
cuadrado", "sin subtítulos", "subtítulos medianos en celeste").

- Why: with several asks in one request the model sometimes leaves one out
  (rehearsal 8: "formato cuadrado", "Formato horizontal", "en celeste" and
  "sin subtítulos" were dropped when combined with other asks, and parsed
  alone). ``PromptParser`` fills the fields the model left EMPTY with what is
  recognised here; a value the model did give is never replaced, because it
  read the whole sentence.
- It is CONSERVATIVE. A missed hint costs nothing (the model's answer stays
  as it was); an inverted one renders the opposite of what was asked. So a
  clause that denies or doubts anything ("no", "sin", "ni", "nunca",
  "tampoco", "evitá", a question) gives no format, colour or size; two
  formats, two colours or two sizes give none; a colour or a size only counts
  right after the subtitles; a ratio in numbers needs its colon and a word
  that says it is a format. "Sin subtítulos" is the only denial read, and
  only when it closes its clause with no other denial or condition before it.

``unsupported_asks``: what a request asks for and the product cannot do yet
(background music, the brand's logo, transitions, effects, a voice-over, a
translation, a clip length). The screen lists them under "Lo que no pudimos
aplicar" instead of saying that everything asked for was applied (rehearsal 9:
"clips de 30 segundos... con música de fondo y el logo de mi marca" showed
"Aplicamos todo lo que pediste").

``clip_length_hint``: the clip length a request names ("clips de 30
segundos", "clips cortos"), as one of the ranges of ``clip_length``. Only
selection v2 (``AI_SELECTION_V2_ENABLED``) applies it; then the ask is no
longer listed as not applied (``prompt_validator.unsupported_entries``).

Matched on the request in lower case and without accents. Nothing here is
logged.
"""

import re
import unicodedata
from typing import Any, Dict, List, Optional, Tuple

# The colour names the parser's system prompt also lists (one table for both).
SUBTITLE_COLORS = {
    "amarillo": "#FFFF00",
    "blanco": "#FFFFFF",
    "rojo": "#FF0000",
    "verde": "#00FF00",
    "celeste": "#00BFFF",
    "negro": "#000000",
    "azul": "#0000FF",
    "naranja": "#FFA500",
    "rosa": "#FF69B4",
    "violeta": "#8A2BE2",
}

_COLOR_WORDS = {
    r"amarill[oa]s?": "amarillo",
    r"blanc[oa]s?": "blanco",
    r"roj[oa]s?": "rojo",
    r"verdes?": "verde",
    r"celestes?": "celeste",
    r"negr[oa]s?": "negro",
    r"azul(?:es)?": "azul",
    r"naranjas?|anaranjad[oa]s?": "naranja",
    r"rosas?|rosad[oa]s?": "rosa",
    r"violetas?": "violeta",
}

_ASPECT_WORDS = {
    r"cuadrad[oa]s?|square": "1:1",
    r"horizontal(?:es)?|apaisad[oa]s?|landscape": "16:9",
    r"vertical(?:es)?|portrait": "9:16",
}
# Only with the colon: "1 x 1 minuto" and "9 x 16 segundos" are not ratios.
_ASPECT_NUMBERS = {
    r"1\s?:\s?1": "1:1",
    r"16\s?:\s?9": "16:9",
    r"9\s?:\s?16": "9:16",
}
_SIZE_WORDS = {
    r"chic[oa]s?|chiquit[oa]s?|pequen[oa]s?": "small",
    r"median[oa]s?": "medium",
    r"grandes?|grandot[ae]s?|enormes?": "large",
}

# Not part of a larger word, number or ratio ("11:10", "1:15").
_LEFT = r"(?<![\w:])"
_RIGHT = r"(?![\w:])"
# A number followed by a unit is a time, not a ratio ("1:15 minutos").
_NO_UNIT = r"(?!\s*(?:s|seg|segs|segundos?|min|mins|minutos?|hs?|horas?)\b)"

# A clause with any of these denies, doubts or compares: nothing is read in it.
_DENIER = re.compile(
    r"\b(?:no|sin|ni|nunca|tampoco|jamas|evit\w*|salvo|excepto|antes|mal|"
    r"en vez de|en lugar de|si)\b"
)

# A word is a format next to a word that says so ("formato cuadrado", "clips
# en vertical", "lo quiero horizontal") or opening its clause ("vertical, con
# subtítulos"). "El plano horizontal del edificio" and "los momentos en
# vertical de la cámara" are what the video shows.
_FORMAT_WORD_CONTEXT = re.compile(
    r"(?:^|\b(?:formato|proporcion|aspecto|relacion|quiero|sea|sean|hacelo|hacelos|"
    r"lo|los|todo|todos|video|videos|clip|clips)\s+(?:en\s+)?(?:formato\s+)?(?:bien\s+|mas\s+)?)$"
)
# A ratio in numbers needs a word before it: "formato 16:9", "clips en 1:1",
# "vertical 9:16". "El momento del 16:9 del partido" is a score.
_FORMAT_NUMBER_CONTEXT = re.compile(
    r"\b(?:formato|proporcion|aspecto|relacion|en|vertical(?:es)?|horizontal(?:es)?|"
    r"cuadrad[oa]s?)\s+(?:de\s+)?$"
)

_SUBTITLE = r"(?:subtitul\w*|subs)"
# Right after the subtitles, at most two words later: "subtítulos chicos
# blancos", "subtítulos medianos en celeste", "letras bien grandes".
_AFTER_SUBTITLE = re.compile(rf"\b(?:{_SUBTITLE}|letras?)\s+(?:\w+\s+){{0,2}}$")
# The same for a colour, unless the words in between name something else that
# has one: "subtítulos con fondo negro".
_COLOR_AFTER_SUBTITLE = re.compile(
    rf"\b(?:{_SUBTITLE}|letras?)\s+(?:(?!(?:con|fondo|borde|bordes|contorno|sombra|resaltado)\b)\w+\s+){{0,2}}$"
)
# "Sin subtítulos" closing its clause. "No saques los subtítulos", "si no hay
# subtítulos" and "sin subtítulos grandes" are not it.
_NO_SUBTITLES = re.compile(
    rf"^(?P<before>.*?)\b(?:sin|sacale|sacales|quitale|quitales)\s+(?:l[oa]s\s+)?{_SUBTITLE}"
    r"\s*(?:$|(?:y|e|porfa|por favor)\b)"
)


def normalize(prompt: Any) -> str:
    """Lower case, no accents, single spaces."""
    text = unicodedata.normalize("NFKD", str(prompt or "").lower())
    text = "".join(ch for ch in text if not unicodedata.combining(ch))
    return re.sub(r"[^\S\n]+", " ", text).strip()


def _clauses(text: str) -> List[Tuple[str, bool]]:
    """
    ``[(clause, is_question)]``: the text cut at its punctuation. A colon
    between digits is a ratio, not a cut.
    """
    parts = re.split(r"([.;,!?¿¡()\n]|(?<!\d):|:(?!\d))", text)
    clauses: List[Tuple[str, bool]] = []
    for index in range(0, len(parts), 2):
        clause = parts[index].strip()
        if not clause:
            continue
        before = parts[index - 1] if index else ""
        after = parts[index + 1] if index + 1 < len(parts) else ""
        clauses.append((clause, before == "¿" or after == "?"))
    return clauses


def _mentions(text: str, words: Dict[str, str]) -> List[str]:
    """The distinct values whose word appears in ``text`` at all."""
    return list(dict.fromkeys(
        value for pattern, value in words.items() if re.search(rf"{_LEFT}(?:{pattern}){_RIGHT}", text)
    ))


def _plain_clauses(text: str) -> List[str]:
    """The clauses that deny, doubt and ask nothing."""
    return [clause for clause, question in _clauses(text) if not question and not _DENIER.search(clause)]


def _asked(clauses: List[str], words: Dict[str, str], context, suffix: str = "") -> List[str]:
    """The distinct values whose word appears in a plain clause after ``context``."""
    found: List[str] = []
    for clause in clauses:
        for pattern, value in words.items():
            for match in re.finditer(rf"{_LEFT}(?:{pattern}){_RIGHT}{suffix}", clause):
                if context.search(clause[: match.start()]) and value not in found:
                    found.append(value)
    return found


def _aspect_ratio(text: str) -> Optional[str]:
    # Two formats in one request ("cuadrado o vertical", "en vertical no, en
    # horizontal") is a sentence to read, not a word to look up.
    if len(_mentions(text, {**_ASPECT_NUMBERS, **_ASPECT_WORDS})) != 1:
        return None
    clauses = _plain_clauses(text)
    found = (
        _asked(clauses, _ASPECT_NUMBERS, _FORMAT_NUMBER_CONTEXT, _NO_UNIT)
        or _asked(clauses, _ASPECT_WORDS, _FORMAT_WORD_CONTEXT)
    )
    return found[0] if found else None


def _subtitle_color(text: str) -> Optional[str]:
    # "Humor negro con subtítulos", "la casa blanca", "vino rosado": a colour
    # is the subtitles' only right after them, and only if it is the one named.
    if len(_mentions(text, _COLOR_WORDS)) != 1:
        return None
    words = {rf"(?:(?:en|de color|color)\s+)?(?:{pattern})": name for pattern, name in _COLOR_WORDS.items()}
    found = _asked(_plain_clauses(text), words, _COLOR_AFTER_SUBTITLE)
    return SUBTITLE_COLORS[found[0]] if len(found) == 1 else None


def _subtitle_size(text: str) -> Optional[str]:
    if len(_asked([text], _SIZE_WORDS, _AFTER_SUBTITLE)) > 1:
        return None  # "letras grandes en el título y subtítulos chicos"
    found = _asked(_plain_clauses(text), _SIZE_WORDS, _AFTER_SUBTITLE)
    return found[0] if len(found) == 1 else None


def _no_subtitles(text: str) -> bool:
    for clause, question in _clauses(text):
        match = _NO_SUBTITLES.search(clause)
        if match and not question and not _DENIER.search(match.group("before")):
            return True
    return False


def recognised_options(prompt: Any) -> Dict[str, Any]:
    """
    ``{field: value}`` of the ProjectConfig options the request names plainly.
    Empty for a request that names none, or names them unclearly.
    """
    text = normalize(prompt)
    if not text:
        return {}
    options: Dict[str, Any] = {}
    aspect_ratio = _aspect_ratio(text)
    if aspect_ratio:
        options["aspect_ratio"] = aspect_ratio
    if _no_subtitles(text):
        options["add_subtitles"] = False
    else:
        color = _subtitle_color(text)
        if color:
            options["subtitle_color"] = color
        size = _subtitle_size(text)
        if size:
            options["subtitle_size"] = size
    return options


# What a request may ask for and no setting covers. The key is what the API
# lists in ``metadata['pte']['ignored']`` with reason ``unsupported``. The
# brand kit is stored with the project but no render reads it yet, so a logo
# is never applied, with or without a kit.
UNSUPPORTED_WORDS = {
    "background_music": r"music\w*|cancion(?:es)?|banda sonora|soundtrack|temas? musical(?:es)?",
    "brand_logo": r"logos?|logotipos?|isologos?|isotipos?|marca de agua|watermark|mi marca",
    "transitions": r"transicion(?:es)?|fundidos?|fades?",
    "effects": r"efectos?|filtros?|animacion(?:es)?|stickers?|gifs?",
    "voiceover": r"voz en off|locucion(?:es)?|doblajes?|doblad[oa]s?",
    "translation": r"traduc\w+|subtitulos? en (?:ingles|portugues|frances|italiano|aleman)",
}
UNSUPPORTED_ASKS = (*UNSUPPORTED_WORDS, "clip_duration")
# What the video talks about, not an ask: "cuando habla del logo nuevo".
_ABOUT = re.compile(
    r"\b(?:habl\w+|sobre|mencion\w+|explic\w+|muestr\w+|cuent\w+|dice|dicen|aparec\w+|"
    r"moment\w+|partes?)\s+(?:\w+\s+){0,3}$"
)
# Music and effects are also things a video has or talks about ("la parte de
# la canción", "el efecto sorpresa"): they are an ask only with a word that
# asks for them before ("ponele", "agregá", "con") or "de fondo" after.
_NEEDS_ASK = frozenset({"background_music", "effects"})
_ASK_BEFORE = re.compile(
    r"\b(?:pon\w+|agreg\w+|sum\w+|met\w+|anad\w+|quiero|con)\s+(?:\w+\s+){0,2}$"
)
_ASK_AFTER = re.compile(r"^\s+(?:\w+\s+)?de fondo\b")

_TIME = r"(?:\d+|un|una|medio|media|dos|tres)\s*(?:s|seg|segs|segundos?|min|mins|minutos?)"
# Not "videos" nor "partes": "un video de 10 minutos" is the source and "la
# parte de los primeros 5 minutos" is where to look.
_CLIP_WORD = r"(?:clips?|cortes?|fragmentos?)"
# "clips de 30 segundos", "cortes de menos de un minuto", "que duren 20 s",
# "clips cortos": a length for the clips. "Los primeros 5 minutos" is where to
# look, not how long a clip is.
_CLIP_DURATION = re.compile(
    rf"\b{_CLIP_WORD}\s+(?:\w+\s+){{0,2}}?(?:de|con)\s+(?:\w+\s+){{0,3}}?{_TIME}\b"
    rf"|\b(?:dure|duren|duracion)\b[^.,;]*?{_TIME}\b"
    rf"|\b{_TIME}\s+(?:de\s+duracion|cada\s+(?:uno|clip))\b"
    rf"|\b{_CLIP_WORD}\s+(?:(?:bien|mas|muy)\s+)?(?:cort[oa]s?|larg[oa]s?|breves?)\b"
)


# The length a request names for its clips, read from the same phrases.
_TIME_VALUE = re.compile(
    r"(?P<amount>\d+|un|una|medio|media|dos|tres)\s*(?P<unit>s|seg|segs|segundos?|min|mins|minutos?)\b"
)
_AMOUNT_WORDS = {"un": 1.0, "una": 1.0, "medio": 0.5, "media": 0.5, "dos": 2.0, "tres": 3.0}
_AT_MOST = re.compile(r"\b(?:menos de|hasta|maximo|como mucho|a lo sumo)\s+(?:de\s+)?$")
_AT_LEAST = re.compile(r"\b(?:mas de|minimo|al menos|por lo menos|como minimo)\s+(?:de\s+)?$")
_SHORT_CLIPS = re.compile(rf"\b{_CLIP_WORD}\s+(?:(?:bien|mas|muy)\s+)?(?:cort[oa]s?|breves?)\b")
_LONG_CLIPS = re.compile(rf"\b{_CLIP_WORD}\s+(?:(?:bien|mas|muy)\s+)?larg[oa]s?\b")


def clip_length_hint(prompt: Any) -> Optional[str]:
    """
    The clip length a request names in words nobody can read two ways:
    ``short``, ``medium`` or ``long`` (``clip_length.CLIP_LENGTH_RANGES``),
    or None.

    - "clips de 30 segundos", "que duren un minuto": the nearest range.
      "De menos de un minuto", "hasta 30 segundos": the longest range that
      never passes it. "De más de un minuto": the shortest that never goes
      under it.
    - "clips cortos" is ``short`` and "clips largos" is ``long``.
    - Conservative, like ``recognised_options``: a clause that denies or
      doubts ("no", "sin", a question) gives nothing, and so do two
      different lengths in one request. The ask then stays listed as not
      applied (``unsupported_asks``) instead of being guessed.
    """
    from apps.videos.services.ai.clip_length import (
        clip_length_at_least,
        clip_length_at_most,
        clip_length_for_seconds,
    )

    text = normalize(prompt)
    if not text:
        return None
    found: List[str] = []
    for clause in _plain_clauses(text):
        match = _CLIP_DURATION.search(clause)
        if not match:
            continue
        if _SHORT_CLIPS.search(match.group(0)):
            found.append("short")
            continue
        if _LONG_CLIPS.search(match.group(0)):
            found.append("long")
            continue
        time = _TIME_VALUE.search(match.group(0))
        if not time:
            continue
        amount = _AMOUNT_WORDS.get(time.group("amount"))
        if amount is None:
            amount = float(time.group("amount"))
        seconds = amount * (60.0 if time.group("unit").startswith("min") else 1.0)
        before = match.group(0)[: time.start()]
        if _AT_MOST.search(before):
            found.append(clip_length_at_most(seconds))
        elif _AT_LEAST.search(before):
            found.append(clip_length_at_least(seconds))
        else:
            found.append(clip_length_for_seconds(seconds))
    distinct = list(dict.fromkeys(found))
    return distinct[0] if len(distinct) == 1 else None


def _is_ask(key: str, clause: str, match) -> bool:
    before, after = clause[: match.start()], clause[match.end():]
    if _ABOUT.search(before):
        return False
    return key not in _NEEDS_ASK or bool(_ASK_BEFORE.search(before) or _ASK_AFTER.search(after))


def unsupported_asks(prompt: Any) -> List[str]:
    """
    Keys of ``UNSUPPORTED_ASKS`` the request asks for, in the table's order.
    One in a clause that denies it ("sin música", "no le pongas efectos") or
    that only says what the video is about asks for nothing: it is not listed.
    """
    text = normalize(prompt)
    if not text:
        return []
    clauses = [clause for clause, _ in _clauses(text) if not _DENIER.search(clause)]
    found: List[str] = []
    for key, pattern in UNSUPPORTED_WORDS.items():
        for clause in clauses:
            if any(
                _is_ask(key, clause, match)
                for match in re.finditer(rf"{_LEFT}(?:{pattern}){_RIGHT}", clause)
            ):
                found.append(key)
                break
    if any(_CLIP_DURATION.search(clause) for clause, _ in _clauses(text)):
        found.append("clip_duration")
    return found
