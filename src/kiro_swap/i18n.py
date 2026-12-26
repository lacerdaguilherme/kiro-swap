"""Messages for humans: gettext from the standard library, English msgids, a pt_BR catalog.

`_("text {name}", name=value)` returns the text in the chosen language with the named placeholders filled
in; `N_("text")` only marks a string that is translated later, where it is shown. The catalog is
`locales/pt_BR/LC_MESSAGES/kswap.mo`, compiled from the `.po` next to it by `tools/compile_messages.py`.

The language is chosen once per run, in this order: the KSWAP_LANG variable, the `ui.language` setting,
then LC_ALL, LC_MESSAGES and LANG. `auto` (or nothing) means "ask the next source"; a language this
program has no catalog for reads as English. What a script reads (`--json`, exit codes) never depends on it.
"""

from __future__ import annotations

import gettext
import os
from pathlib import Path
from typing import Mapping

DOMAIN = "kswap"
LOCALE_DIR = Path(__file__).resolve().parent / "locales"
ENGLISH = "en"
BRAZILIAN = "pt_BR"
LANGUAGES = (ENGLISH, BRAZILIAN)  # what `ui.language` accepts besides "auto"
AUTO = "auto"
ENV_LANG = "KSWAP_LANG"
_LOCALE_VARIABLES = ("LC_ALL", "LC_MESSAGES", "LANG")  # the first one that is not empty wins, as in POSIX

_translation: gettext.NullTranslations = gettext.NullTranslations()
_current = ENGLISH


def N_(msgid: str) -> str:
    """Mark `msgid` for the catalog without translating it now (a module-level text, translated by `_` when shown)."""
    return msgid


def _(msgid: str, **params: object) -> str:
    """`msgid` in the current language; with keyword arguments, its `{name}` placeholders are filled in."""
    text = _translation.gettext(msgid) if msgid else msgid  # gettext("") would return the catalog header
    return text.format(**params) if params else text


def normalize(value: str | None, *, strict: bool = False) -> str | None:
    """`en` or `pt_BR` for a language or locale name (`pt_BR.UTF-8`, `pt-br`, `C`, `fr_FR`...); None for auto or nothing.

    A locale of a language kswap has no catalog for (`fr_FR`) reads as English, since the user did choose a locale.
    With `strict` (KSWAP_LANG, `ui.language`) only pt, en, C and POSIX are a choice: any other word is not one, so it
    reads as auto and the next source decides, instead of overriding it with English."""
    name = (value or "").strip().split(".")[0].split("@")[0].replace("-", "_")
    if not name or name.lower() == AUTO:
        return None
    language = name.lower().split("_")[0]
    if strict and language not in ("pt", "en", "c", "posix"):
        return None
    return BRAZILIAN if language == "pt" else ENGLISH  # C, POSIX and any other language: English


def resolve(environ: Mapping[str, str], configured: str | None = None) -> str:
    """The language to use: KSWAP_LANG, else the configured one, else the locale variables, else English."""
    chosen = normalize(environ.get(ENV_LANG), strict=True) or normalize(configured, strict=True)
    if chosen:
        return chosen
    for name in _LOCALE_VARIABLES:
        if environ.get(name):
            return normalize(environ[name]) or ENGLISH
    return ENGLISH


def use(language: str) -> str:
    """Switch to `language` (`en` or `pt_BR`; anything else is English); returns the one in effect.

    A catalog that is missing or unreadable leaves English in place: a message is never lost to a bad install."""
    global _translation, _current
    _translation, _current = gettext.NullTranslations(), ENGLISH
    if language == BRAZILIAN:
        try:
            found = gettext.translation(DOMAIN, str(LOCALE_DIR), languages=[BRAZILIAN], fallback=False)
        except Exception:  # absent, truncated or not a catalog: English is the fallback  # noqa: BLE001
            found = None
        if found is not None:
            _translation, _current = found, BRAZILIAN
    return _current


def current() -> str:
    return _current


_YES_ANSWERS = {ENGLISH: ("y", "yes"), BRAZILIAN: ("y", "yes", "s", "sim")}  # what a [y/N] (or [s/N]) question takes as a yes


def is_yes(answer: str) -> bool:
    """True when `answer` to a confirmation question means yes, in the language in use (anything else is no)."""
    return answer.strip().lower() in _YES_ANSWERS[_current]
