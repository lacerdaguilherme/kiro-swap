#!/usr/bin/env python3
"""Compile the message catalogs (`.po` to `.mo`) with the standard library only: no msgfmt needed.

    python tools/compile_messages.py            compile every catalog under src/kiro_swap/locales
    python tools/compile_messages.py --check    change nothing; exit 1 when a .mo is stale or a catalog has a problem
    python tools/compile_messages.py --update   add every marked msgid that a .po lacks (empty msgstr, to translate)

A message is marked in the source with `_("...")` or `N_("...")` (kiro_swap.i18n). A catalog has a problem when
a marked msgid has no translation, a translation drops or renames a `{placeholder}`, an entry is fuzzy, or an
entry no longer exists in the source. The .mo files are committed, so the package works from a plain checkout.
"""

from __future__ import annotations

import ast
import re
import string
import struct
import sys
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SOURCE = ROOT / "src" / "kiro_swap"
LOCALES = SOURCE / "locales"
CATALOG = "kswap"
MARKERS = ("_", "N_")
MO_MAGIC = 0x950412DE
HEADER = "Content-Type: text/plain; charset=UTF-8\nContent-Transfer-Encoding: 8bit\nLanguage: {language}\n"
_ESCAPES = {"n": "\n", "t": "\t", '"': '"', "\\": "\\"}


@dataclass
class Catalog:
    """What a .po holds: msgid -> msgstr, and the msgids flagged fuzzy."""

    entries: dict[str, str] = field(default_factory=dict)
    fuzzy: set[str] = field(default_factory=set)


@dataclass(frozen=True)
class Marked:
    """A `_()` or `N_()` call whose first argument is a literal string."""

    msgid: str
    where: str
    params: frozenset[str] | None  # keyword names of a `_()` call; None for N_() and for a call with **kwargs


# --- .po ----------------------------------------------------------------------------------------------------


def quote(text: str) -> str:
    """`text` as the quoted lines of a .po entry (one line, or a leading "" and one line per line of text)."""
    def one(piece: str) -> str:
        return '"' + piece.replace("\\", "\\\\").replace('"', '\\"').replace("\t", "\\t").replace("\n", "\\n") + '"'

    lines = text.split("\n")
    if len(lines) == 1:
        return one(text)
    pieces = [line + "\n" for line in lines[:-1]] + ([lines[-1]] if lines[-1] else [])
    return '""\n' + "\n".join(one(piece) for piece in pieces)


def _unquote(line: str) -> str:
    body = line.strip()
    if len(body) < 2 or body[0] != '"' or body[-1] != '"':
        raise ValueError(f"not a quoted string: {line!r}")
    return re.sub(r"\\(.)", lambda found: _ESCAPES.get(found.group(1), found.group(1)), body[1:-1])


def parse_po(text: str) -> Catalog:
    """The entries of a .po file (plural forms and contexts are not used here and are refused)."""
    catalog = Catalog()
    msgid: list[str] | None = None
    msgstr: list[str] | None = None
    current: list[str] | None = None
    fuzzy = False

    def close() -> None:
        nonlocal msgid, msgstr, fuzzy
        if msgid is not None and msgstr is not None:
            key = "".join(msgid)
            catalog.entries[key] = "".join(msgstr)
            if fuzzy and key:
                catalog.fuzzy.add(key)
        msgid, msgstr, fuzzy = None, None, False

    for number, raw in enumerate(text.splitlines(), 1):
        line = raw.strip()
        if not line:
            close()
        elif line.startswith("#~"):
            continue
        elif line.startswith("#"):
            fuzzy = fuzzy or (line.startswith("#,") and "fuzzy" in line)
        elif line.startswith("msgid_plural") or line.startswith("msgctxt"):
            raise ValueError(f"line {number}: plural forms and contexts are not supported")
        elif line.startswith("msgid "):
            if msgstr is not None:
                close()
            msgid = [_unquote(line[6:])]
            current = msgid
        elif line.startswith("msgstr "):
            msgstr = [_unquote(line[7:])]
            current = msgstr
        elif line.startswith('"') and current is not None:
            current.append(_unquote(line))
        else:
            raise ValueError(f"line {number}: cannot read {raw!r}")
    close()
    return catalog


def render_entry(msgid: str, msgstr: str, where: str = "") -> str:
    return (f"#: {where}\n" if where else "") + f"msgid {quote(msgid)}\nmsgstr {quote(msgstr)}\n"


# --- .mo ----------------------------------------------------------------------------------------------------


def compile_mo(catalog: Catalog) -> bytes:
    """The binary catalog: every translated entry (an empty msgstr is untranslated), sorted by msgid, no hash table."""
    messages = {key.encode("utf-8"): value.encode("utf-8") for key, value in catalog.entries.items() if value and key not in catalog.fuzzy}
    keys = sorted(messages)
    ids = strs = b""
    offsets = []
    for key in keys:
        offsets.append((len(ids), len(key), len(strs), len(messages[key])))
        ids += key + b"\0"
        strs += messages[key] + b"\0"
    key_start = 7 * 4 + 16 * len(keys)
    value_start = key_start + len(ids)
    key_table = [x for o1, l1, _o2, _l2 in offsets for x in (l1, o1 + key_start)]
    value_table = [x for _o1, _l1, o2, l2 in offsets for x in (l2, o2 + value_start)]
    head = struct.pack("<Iiiiiii", MO_MAGIC, 0, len(keys), 7 * 4, 7 * 4 + len(keys) * 8, 0, 0)
    table = struct.pack(f"<{len(key_table) + len(value_table)}i", *key_table, *value_table)
    return head + table + ids + strs


# --- the source ---------------------------------------------------------------------------------------------


def marked_messages(source: Path = SOURCE) -> list[Marked]:
    """Every `_("literal", name=...)` and `N_("literal")` in the package, in file order."""
    found: list[Marked] = []
    for path in sorted(source.glob("*.py")):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"), str(path))):
            if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in MARKERS and node.args):
                continue
            first = node.args[0]
            if isinstance(first, ast.Constant) and isinstance(first.value, str):
                keywords = {k.arg for k in node.keywords}
                params = frozenset(keywords) if node.func.id == "_" and None not in keywords else None  # None: N_ or **kwargs, not checked
                found.append(Marked(first.value, f"{path.name}:{node.lineno}", params))
    return found


def placeholders(text: str) -> list[tuple[str, str, str]]:
    """The `{name}`, `{name:spec}` and `{name!r}` fields of a format string, as sorted (name, spec, conversion) triples."""
    return sorted((name, spec or "", conv or "") for _lit, name, spec, conv in string.Formatter().parse(text) if name is not None)


# --- checks -------------------------------------------------------------------------------------------------


def source_problems(marked: list[Marked]) -> list[str]:
    """A `_("... {name}", name=...)` call whose keywords are not exactly the placeholders of its msgid."""
    problems = []
    for item in marked:
        if item.params is None:
            continue
        names = {name for name, _spec, _conv in placeholders(item.msgid)}
        if names != set(item.params):
            problems.append(f"{item.where}: placeholders {sorted(names)} but keywords {sorted(item.params)} in {item.msgid!r}")
    return problems


def catalog_problems(po_path: Path, marked: list[Marked]) -> list[str]:
    """What is wrong with one .po compared to the source and to its .mo (empty list: fine)."""
    catalog = parse_po(po_path.read_text(encoding="utf-8"))
    problems: list[str] = []
    wanted = {item.msgid for item in marked}
    for item in marked:
        translated = catalog.entries.get(item.msgid, "")
        if item.msgid in catalog.fuzzy:
            problems.append(f"{item.where}: fuzzy entry {item.msgid!r}")
        elif not translated:
            problems.append(f"{item.where}: no translation for {item.msgid!r}")
        elif placeholders(translated) != placeholders(item.msgid):
            problems.append(f"{item.where}: placeholders differ in {item.msgid!r}")
    problems += [f"{po_path.name}: not in the source any more: {key!r}" for key in catalog.entries if key and key not in wanted]
    mo_path = po_path.with_suffix(".mo")
    if not mo_path.is_file() or mo_path.read_bytes() != compile_mo(catalog):
        problems.append(f"{mo_path.name} is stale: run python tools/compile_messages.py")
    return problems


def po_files(locales: Path = LOCALES) -> list[Path]:
    return sorted(locales.glob(f"*/LC_MESSAGES/{CATALOG}.po"))


def compile_all(locales: Path = LOCALES) -> list[Path]:
    written = []
    for po_path in po_files(locales):
        po_path.with_suffix(".mo").write_bytes(compile_mo(parse_po(po_path.read_text(encoding="utf-8"))))
        written.append(po_path.with_suffix(".mo"))
    return written


def update_all(marked: list[Marked], locales: Path = LOCALES) -> int:
    """Append an untranslated entry for each marked msgid a catalog lacks; returns how many were added."""
    added = 0
    for po_path in po_files(locales):
        known = parse_po(po_path.read_text(encoding="utf-8")).entries
        missing: dict[str, str] = {}
        for item in marked:
            if item.msgid not in known and item.msgid not in missing:
                missing[item.msgid] = item.where.split(":")[0]
        if missing:
            with po_path.open("a", encoding="utf-8") as handle:
                handle.write("".join("\n" + render_entry(msgid, "", where) for msgid, where in missing.items()))
            added += len(missing)
    return added


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    marked = marked_messages(SOURCE)
    if "--update" in args:
        print(f"{update_all(marked, LOCALES)} entries added")
        return 0
    if "--check" in args:
        problems = source_problems(marked) + [problem for po_path in po_files(LOCALES) for problem in catalog_problems(po_path, marked)]
        print("\n".join(problems) if problems else "catalogs are up to date")
        return 1 if problems else 0
    for path in compile_all(LOCALES):
        print(f"wrote {path.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
