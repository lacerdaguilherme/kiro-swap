"""Text that came from outside, made safe for a terminal.

An e-mail from an import file or `whoami`, or a file name in `unclaimed/`, may hold ESC, OSC or CSI
sequences that rewrite what the terminal shows (erase a line, forge the "active" row, set the title).
Everything kswap prints as plain text goes through `printable`; `--json` keeps the original value,
because JSON escapes control characters itself.
"""

from __future__ import annotations

import re
import unicodedata

REPLACEMENT = "?"
# control (Cc: C0, DEL, C1), format (Cf: bidi overrides, zero-width), surrogate, private use, unassigned,
# and the line and paragraph separators
_UNSAFE = frozenset({"Cc", "Cf", "Cs", "Co", "Cn", "Zl", "Zp"})


# What an account word (number, alias, e-mail) may be made of when a shell script gets it: no quote, `$`, backtick,
# glob, space or backslash, so even a careless script cannot expand it.
_SAFE_WORD = re.compile(r"[A-Za-z0-9@._+-]+")


def is_safe_word(text: str) -> bool:
    """True when `text` is a plain word: ASCII letters, digits and `@ . _ + -` only."""
    return _SAFE_WORD.fullmatch(text) is not None


def is_clean(text: str) -> bool:
    """True when `text` has nothing `printable` would replace (a newline counts as unsafe)."""
    return printable(text) == text


def printable(text: str, *, keep_newlines: bool = False) -> str:
    """`text` with every character that is not safe to print replaced by `?` (newlines kept on request)."""
    return "".join(
        char if (keep_newlines and char == "\n") or unicodedata.category(char) not in _UNSAFE else REPLACEMENT
        for char in text
    )
