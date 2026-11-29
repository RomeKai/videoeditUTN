"""
Prompt-to-Edit: the options a request names in words nobody can read two ways
("formato cuadrado", "sin subtítulos", "subtítulos medianos en celeste"), recognised
without the model.

Why: with several asks in one request the model sometimes leaves one out
(rehearsal 8: "formato cuadrado", "Formato horizontal", "en celeste" and "sin
subtítulos" were dropped when combined with other asks, and parsed alone).
``PromptParser`` fills the fields the model left EMPTY with what is recognised
here; a value the model did give is never replaced, because it read the whole
sentence.

Only fixed vocabulary, matched on the request in lower case and without
accents. A word that is denied ("no lo quiero cuadrado"), two different
formats or two different colours give nothing: an unclear request is the
model's to read, not this table's. Nothing here is logged.
"""

import re
import unicodedata
from typing import Any, Dict, List, Optional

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

# Words are only read as a format next to a word that says so ("formato
# cuadrado", "clips en vertical", "lo quiero horizontal") or opening a clause
# ("vertical, con subtítulos"): "la barra horizontal" is what the video shows.
_ASPECT_WORDS = {
    r"cuadrad[oa]s?|square": "1:1",
    r"horizontal(?:es)?|apaisad[oa]s?|landscape": "16:9",
    r"vertical(?:es)?|portrait": "9:16",
}
# A ratio in numbers is always a format.
_ASPECT_NUMBERS = {
    r"1\s?[:x]\s?1": "1:1",
    r"16\s?[:x]\s?9": "16:9",
    r"9\s?[:x]\s?16": "9:16",
}
_FORMAT_CONTEXT = re.compile(
    r"(?:^|[.,;:]\s*|\b(?:formato|video|videos|clip|clips|proporcion|aspecto|relacion|"
    r"quiero|sea|sean|hacelo|hacelos|lo|los|todo|todos|en)\s+(?:bien\s+|mas\s+)?)$"
)

# Not part of a larger number or ratio ("11:10", "1:15").
_LEFT = r"(?<![\w:])"
_RIGHT = r"(?![\w:])"
# "no", "sin", "ni", "nada de" up to two words before the match deny it
# ("no lo quiero cuadrado"); an "y" in between starts another ask.
_DENIED = re.compile(
    r"\b(?:no|sin|ni|nunca|nada de|en vez de|en lugar de)\s+(?:(?!(?:y|e|pero)\b)\w+\s+){0,2}$"
)
_SUBTITLE = r"(?:subtitul\w*|subs)"
# "sin subtítulos" closing its clause: "no quiero subtítulos rojos" is about
# the colour, not about having them.
_NO_SUBTITLES = re.compile(
    rf"\b(?:sin|sacale|sacales|sacar|saca|quita|quitale|quitar|no\s+(?:\w+\s+){{0,3}}?)\s*(?:l[oa]s\s+)?{_SUBTITLE}"
    r"\s*(?:$|[.,;:!?)]|(?:y|e|ni|pero|porfa|por favor)\b)"
)
_SUBTITLE_WORD = re.compile(rf"\b(?:{_SUBTITLE}|letras?|textos?)\b")
# A size right after the subtitles: "subtítulos chicos blancos", "letras bien grandes".
_SIZE_WORDS = {
    r"chic[oa]s?|chiquit[oa]s?|pequen[oa]s?": "small",
    r"median[oa]s?": "medium",
    r"grandes?|grandot[ae]s?|enormes?": "large",
}
_AFTER_SUBTITLE = re.compile(rf"\b(?:{_SUBTITLE}|letras?)\s+(?:(?:bien|mas|muy|\w+[oa]s)\s+)?$")
# The colour of something else: "fondo negro", "remera roja".
_OTHER_NOUN = re.compile(r"\b(?:fondo|remera|camisa|pantalla|auto|pared|luz|luces)\s+(?:de\s+color\s+|color\s+|en\s+)?$")


def normalize(prompt: Any) -> str:
    """Lower case, no accents, single spaces."""
    text = unicodedata.normalize("NFKD", str(prompt or "").lower())
    text = "".join(ch for ch in text if not unicodedata.combining(ch))
    return re.sub(r"\s+", " ", text).strip()


def _mentions(text: str, words: Dict[str, str]) -> List[str]:
    """The distinct values whose word appears in ``text`` at all."""
    return list(dict.fromkeys(
        value for pattern, value in words.items() if re.search(rf"{_LEFT}(?:{pattern}){_RIGHT}", text)
    ))


def _asked(text: str, words: Dict[str, str], skip=None, context=None) -> List[str]:
    """
    The distinct values whose word appears in ``text`` and is not denied.
    ``skip``: what comes before makes it something else; ``context``: what
    must come before for it to count.
    """
    found: List[str] = []
    for pattern, value in words.items():
        for match in re.finditer(rf"{_LEFT}(?:{pattern}){_RIGHT}", text):
            before = text[: match.start()]
            if _DENIED.search(before) or (skip is not None and skip.search(before)):
                continue
            if context is not None and not context.search(before):
                continue
            if value not in found:
                found.append(value)
    return found


def _aspect_ratio(text: str) -> Optional[str]:
    # Two formats in one request ("cuadrado o vertical", "no cuadrado, mejor
    # vertical") is a sentence to read, not a word to look up.
    if len(_mentions(text, {**_ASPECT_NUMBERS, **_ASPECT_WORDS})) != 1:
        return None
    found = _asked(text, _ASPECT_NUMBERS) or _asked(text, _ASPECT_WORDS, context=_FORMAT_CONTEXT)
    return found[0] if found else None


def _subtitle_color(text: str) -> Optional[str]:
    if not _SUBTITLE_WORD.search(text) or len(_mentions(text, _COLOR_WORDS)) != 1:
        return None
    found = _asked(text, _COLOR_WORDS, skip=_OTHER_NOUN)
    return SUBTITLE_COLORS[found[0]] if found else None


def _subtitle_size(text: str) -> Optional[str]:
    found = _asked(text, _SIZE_WORDS, context=_AFTER_SUBTITLE)
    return found[0] if len(found) == 1 else None


def recognised_options(prompt: Any) -> Dict[str, Any]:
    """
    ``{field: value}`` of the ProjectConfig options the request names in fixed
    words. Empty for a request that names none, or names them unclearly.
    """
    text = normalize(prompt)
    if not text:
        return {}
    options: Dict[str, Any] = {}
    aspect_ratio = _aspect_ratio(text)
    if aspect_ratio:
        options["aspect_ratio"] = aspect_ratio
    if _NO_SUBTITLES.search(text):
        options["add_subtitles"] = False
    else:
        color = _subtitle_color(text)
        if color:
            options["subtitle_color"] = color
        size = _subtitle_size(text)
        if size:
            options["subtitle_size"] = size
    return options
