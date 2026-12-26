"""tools/compile_messages.py: the .po reader, the .mo writer (read back by gettext), the source scan and the checks."""

from __future__ import annotations

import gettext
import io

import pytest
from tools_loader import load_compile_messages

tool = load_compile_messages()

PO = '''# a comment
msgid ""
msgstr ""
"Content-Type: text/plain; charset=UTF-8\\n"

#: cli.py
msgid "Saved {label}"
msgstr "Salvou {label}"

msgid "two\\nlines \\"quoted\\" \\\\ and\\ttab"
msgstr ""
"duas\\n"
"linhas"

#, fuzzy
msgid "unsure"
msgstr "incerto"

#~ msgid "gone"
#~ msgstr "foi"
'''


def test_the_po_reader_handles_comments_continuations_escapes_and_fuzzy():
    catalog = tool.parse_po(PO)
    assert catalog.entries["Saved {label}"] == "Salvou {label}"
    assert catalog.entries['two\nlines "quoted" \\ and\ttab'] == "duas\nlinhas"
    assert catalog.fuzzy == {"unsure"} and "gone" not in catalog.entries


@pytest.mark.parametrize("bad", ['msgid_plural "x"', 'msgctxt "x"', "garbage here", "msgid unquoted"])
def test_the_po_reader_refuses_what_it_does_not_support(bad):
    with pytest.raises(ValueError):
        tool.parse_po(bad)


@pytest.mark.parametrize("text", ["one line", "a\nb", "a\nb\n", 'q"uote\\ back\ttab', "", "trailing\n\n"])
def test_quote_and_parse_are_inverse(text):
    catalog = tool.parse_po(f"msgid {tool.quote(text)}\nmsgstr {tool.quote('x')}\n")
    assert list(catalog.entries) == [text]


def test_the_mo_is_read_back_by_gettext_and_leaves_out_what_is_untranslated_or_fuzzy():
    catalog = tool.parse_po(PO + '\nmsgid "empty"\nmsgstr ""\n')
    translation = gettext.GNUTranslations(io.BytesIO(tool.compile_mo(catalog)))
    assert translation.gettext("Saved {label}") == "Salvou {label}"
    assert translation.gettext('two\nlines "quoted" \\ and\ttab') == "duas\nlinhas"
    assert translation.gettext("unsure") == "unsure" and translation.gettext("empty") == "empty"


def test_the_mo_is_deterministic():
    one, two = tool.parse_po(PO), tool.parse_po(PO)
    assert tool.compile_mo(one) == tool.compile_mo(two)


def test_placeholders_are_compared_by_name_and_spec():
    assert tool.placeholders("{b} and {a:.1f} {a:.1f}") == [("a", ".1f", ""), ("a", ".1f", ""), ("b", "", "")]
    assert tool.placeholders("{{literal}} {x!r}") == [("x", "", "r")]


def test_a_translation_that_drops_or_changes_the_conversion_is_a_problem(tmp_path):
    po = GOOD.replace('msgid "with {name}"\nmsgstr "com {name}"', 'msgid "with {name}"\nmsgstr "com {name!r}"')
    assert any("placeholder" in line for line in problems(tmp_path, po))


SOURCE = '''
from .i18n import N_, _

TEXT = N_("later {x}")

def f(name):
    _("plain")
    _("with {name}", name=name)
    _(TEXT, x=1)
    other("not marked")
'''


def make_tree(tmp_path, po_text, mo=True, source=SOURCE):
    src = tmp_path / "pkg"
    folder = src / "locales" / "pt_BR" / "LC_MESSAGES"
    folder.mkdir(parents=True)
    (src / "mod.py").write_text(source)
    (folder / "kswap.po").write_text(po_text, encoding="utf-8")
    if mo:
        (folder / "kswap.mo").write_bytes(tool.compile_mo(tool.parse_po(po_text)))
    return src


def test_the_source_scan_finds_the_literal_marks_and_their_keywords(tmp_path):
    src = make_tree(tmp_path, "")
    found = {(m.msgid, m.params) for m in tool.marked_messages(src)}
    assert found == {("later {x}", None), ("plain", frozenset()), ("with {name}", frozenset({"name"}))}


GOOD = 'msgid ""\nmsgstr "Content-Type: text/plain; charset=UTF-8\\n"\n\nmsgid "plain"\nmsgstr "simples"\n\nmsgid "with {name}"\nmsgstr "com {name}"\n\nmsgid "later {x}"\nmsgstr "depois {x}"\n'


def problems(tmp_path, po_text, **kwargs):
    src = make_tree(tmp_path, po_text, **kwargs)
    return tool.catalog_problems(tool.po_files(src / "locales")[0], tool.marked_messages(src))


def test_a_complete_catalog_has_no_problem(tmp_path):
    assert problems(tmp_path, GOOD) == []


@pytest.mark.parametrize("edit, expected", [
    (lambda po: po.replace('msgstr "simples"', 'msgstr ""'), "no translation for 'plain'"),
    (lambda po: po.replace("com {name}", "com {nome}"), "placeholders differ in 'with {name}'"),
    (lambda po: po.replace("com {name}", "com"), "placeholders differ"),
    (lambda po: po.replace('msgid "plain"', '#, fuzzy\nmsgid "plain"'), "fuzzy entry 'plain'"),
    (lambda po: po + '\nmsgid "old"\nmsgstr "velho"\n', "not in the source any more: 'old'"),
])
def test_a_catalog_with_a_problem_says_which(tmp_path, edit, expected):
    assert any(expected in line for line in problems(tmp_path, edit(GOOD), mo=False))


def test_a_stale_or_missing_mo_is_a_problem(tmp_path):
    src = make_tree(tmp_path, GOOD)
    po = tool.po_files(src / "locales")[0]
    marked = tool.marked_messages(src)
    assert tool.catalog_problems(po, marked) == []
    po.write_text(GOOD.replace("simples", "simples!"), encoding="utf-8")
    assert any("stale" in line for line in tool.catalog_problems(po, marked))
    po.with_suffix(".mo").unlink()
    assert any("stale" in line for line in tool.catalog_problems(po, marked))


def test_update_adds_only_the_missing_msgids_and_compile_writes_the_mo(tmp_path):
    src = make_tree(tmp_path, GOOD.replace('\nmsgid "later {x}"\nmsgstr "depois {x}"\n', ""), mo=False)
    marked = tool.marked_messages(src)
    assert tool.update_all(marked, src / "locales") == 1
    assert tool.update_all(marked, src / "locales") == 0
    po = tool.po_files(src / "locales")[0]
    assert '#: mod.py\nmsgid "later {x}"\nmsgstr ""' in po.read_text()
    written = tool.compile_all(src / "locales")
    assert written == [po.with_suffix(".mo")] and po.with_suffix(".mo").is_file()


def test_main_compiles_checks_and_updates(tmp_path, monkeypatch, capsys):
    src = make_tree(tmp_path, GOOD, mo=False)
    monkeypatch.setattr(tool, "SOURCE", src)
    monkeypatch.setattr(tool, "LOCALES", src / "locales")
    monkeypatch.setattr(tool, "ROOT", tmp_path)
    assert tool.main(["--check"]) == 1 and "stale" in capsys.readouterr().out
    assert tool.main([]) == 0 and "kswap.mo" in capsys.readouterr().out
    assert tool.main(["--check"]) == 0 and "up to date" in capsys.readouterr().out
    assert tool.main(["--update"]) == 0 and "0 entries added" in capsys.readouterr().out

