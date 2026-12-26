"""The pt_BR catalog: complete, current, placeholder for placeholder the same, and every message for humans is marked."""

from __future__ import annotations

import ast
import re
from pathlib import Path

import pytest
from tools_loader import load_compile_messages

from kiro_swap import cliparse, i18n

tool = load_compile_messages()
SOURCE = Path(tool.SOURCE)
MARKED = tool.marked_messages(SOURCE)
PO = tool.po_files(tool.LOCALES)[0]
CATALOG = tool.parse_po(PO.read_text(encoding="utf-8"))


def test_the_catalog_translates_every_marked_message_and_the_mo_is_current():
    assert tool.catalog_problems(PO, MARKED) == []


def test_every_call_passes_exactly_the_placeholders_of_its_msgid():
    assert tool.source_problems(MARKED) == []


def test_there_is_one_catalog_and_it_is_brazilian_portuguese():
    assert [path.parent.parent.name for path in tool.po_files(tool.LOCALES)] == ["pt_BR"]
    assert CATALOG.entries[""].count("Language: pt_BR") == 1 and "charset=UTF-8" in CATALOG.entries[""]


def test_the_placeholders_are_the_same_in_both_languages_with_the_same_formats():
    for msgid in {item.msgid for item in MARKED}:
        assert tool.placeholders(CATALOG.entries[msgid]) == tool.placeholders(msgid), msgid


def test_the_translations_have_accents_where_portuguese_needs_them():
    text = " ".join(CATALOG.entries.values())
    assert all(word in text for word in ("não", "conexão", "região", "Créditos", "Aviso", "senha"))
    assert " nao " not in text and "voce" not in text and "Credito " not in text


def test_a_question_asks_s_n_in_portuguese_and_y_n_in_english():
    for msgid, text in CATALOG.entries.items():
        assert ("[y/N]" in msgid) == ("[s/N]" in text), msgid
        assert "[y/N]" not in text


def test_the_help_keeps_the_left_column_of_every_command_in_both_languages():
    for entry in cliparse._HELP_ENTRIES:
        theirs = CATALOG.entries[entry]
        assert [line[:29] for line in theirs.split("\n")] == [line[:29] for line in entry.split("\n")], entry


def test_the_help_lines_keep_the_same_number_of_lines():
    for entry in cliparse._HELP_ENTRIES:
        assert CATALOG.entries[entry].count("\n") == entry.count("\n"), entry


def test_the_catalog_has_one_entry_per_marked_message_and_no_other():
    ours = [item.msgid for item in MARKED]
    assert len(CATALOG.entries) - 1 == len(set(ours))


# --- every message for humans is marked ---------------------------------------------------------------------


_SPEAKERS = {"_out", "_warn", "print", "notify", "Notice", "_busy", "_change", "_ask"}
_ALLOWED = {"kswap: "}  # a prefix, not a message
_WORD = re.compile(r"[A-Za-z]{4,}")


def _raised(node: ast.AST) -> ast.Call | None:
    if isinstance(node, ast.Raise) and isinstance(node.exc, ast.Call):
        return node.exc
    return None


def _unmarked_texts(tree: ast.AST) -> list[tuple[int, str]]:
    marked = {id(inner) for call in ast.walk(tree) if isinstance(call, ast.Call) and getattr(call.func, "id", "") in ("_", "N_")
              for inner in ast.walk(call)}
    found = []
    for node in ast.walk(tree):
        call = _raised(node) or (node if isinstance(node, ast.Call) else None)
        if call is None:
            continue
        name = getattr(call.func, "id", getattr(call.func, "attr", ""))
        if not (_raised(node) or name in _SPEAKERS):
            continue
        for arg in call.args:
            top = arg.values if isinstance(arg, ast.JoinedStr) else [arg]  # the text itself: one word is a message
            for part in ast.walk(arg):
                if id(part) in marked or not (isinstance(part, ast.Constant) and isinstance(part.value, str)):
                    continue
                words = _WORD.search(part.value) and (any(part is each for each in top) or " " in part.value.strip())
                if words and part.value not in _ALLOWED:
                    found.append((part.lineno, part.value))
    return found


@pytest.mark.parametrize("path", sorted(SOURCE.glob("*.py")), ids=lambda p: p.name)
def test_no_message_for_humans_is_left_out_of_the_catalog(path):
    leftovers = _unmarked_texts(ast.parse(path.read_text(encoding="utf-8")))
    allowed = {  # not for humans: programming errors, data of a file format, values another program reads
        ("kirodb.py", "backups_mode must be one of"),
        ("kirodb.py", "unreachable"),
    }
    assert [item for item in leftovers if not any(item[1].startswith(text) and path.name == name for name, text in allowed)] == []


def test_the_lint_itself_sees_an_unmarked_message():
    tree = ast.parse('raise ValidationError("this is a message")\n_warn(f"another one {x}")\nraise E(_("marked"))\nprint("kswap: ")')
    assert [text for _line, text in _unmarked_texts(tree)] == ["this is a message", "another one "]


def test_a_catalog_loaded_for_real_translates_a_known_message():
    assert i18n.use("pt_BR") == "pt_BR"
    assert i18n._("Cancelled") == "Cancelado"
    assert i18n._("Saved {label}", label="conta 1") == "Salvou conta 1"
