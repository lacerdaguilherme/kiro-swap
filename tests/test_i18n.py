"""i18n: the language is chosen from KSWAP_LANG, the configured one, then the locale; a missing catalog reads as English."""

from __future__ import annotations

import pytest

from tools_loader import load_compile_messages

from kiro_swap import i18n
from kiro_swap.i18n import N_, _


@pytest.mark.parametrize("value, expected", [
    ("pt_BR", "pt_BR"), ("pt_BR.UTF-8", "pt_BR"), ("pt-BR", "pt_BR"), ("PT_br", "pt_BR"), ("pt", "pt_BR"), ("pt_PT.utf8", "pt_BR"),
    ("pt_BR@euro", "pt_BR"), ("en", "en"), ("en_US.UTF-8", "en"), ("C", "en"), ("POSIX", "en"), ("C.UTF-8", "en"), ("fr_FR", "en"),
    ("auto", None), ("AUTO", None), ("", None), ("  ", None), (None, None),
])
def test_a_language_or_locale_name_reads_as_en_pt_br_or_nothing(value, expected):
    assert i18n.normalize(value) == expected


@pytest.mark.parametrize("environ, configured, expected", [
    ({}, None, "en"),
    ({"LANG": "pt_BR.UTF-8"}, None, "pt_BR"),
    ({"LANG": "pt_BR.UTF-8", "LC_MESSAGES": "en_US.UTF-8"}, None, "en"),  # LC_MESSAGES beats LANG
    ({"LANG": "en_US", "LC_MESSAGES": "en_US", "LC_ALL": "pt_BR"}, None, "pt_BR"),  # LC_ALL beats both
    ({"LC_ALL": "", "LANG": "pt_BR"}, None, "pt_BR"),  # an empty variable counts as unset
    ({"LC_ALL": "C", "LANG": "pt_BR"}, None, "en"),  # C is a choice: it stops the search
    ({"LANG": "pt_BR"}, "en", "en"),  # the setting beats the locale
    ({"LANG": "en_US"}, "pt_BR", "pt_BR"),
    ({"LANG": "pt_BR"}, "auto", "pt_BR"),  # auto asks the next source
    ({"KSWAP_LANG": "pt_BR", "LANG": "en_US"}, "en", "pt_BR"),  # the variable beats the setting
    ({"KSWAP_LANG": "en", "LANG": "pt_BR"}, "pt_BR", "en"),
    ({"KSWAP_LANG": "auto", "LANG": "pt_BR"}, None, "pt_BR"),
    ({"KSWAP_LANG": "klingon", "LANG": "pt_BR"}, None, "pt_BR"),  # not a language kswap knows: as if it were not set
    ({"KSWAP_LANG": "portugues", "LANG": "en_US"}, "pt_BR", "pt_BR"),  # ... so it does not beat ui.language either
    ({"KSWAP_LANG": "fr", "LANG": "pt_BR"}, "en", "en"),
    ({"KSWAP_LANG": "C"}, "pt_BR", "en"),  # C is a choice
    ({"LANG": "fr_FR"}, None, "en"),  # a locale of another language reads as English
])
def test_the_language_comes_from_the_variable_then_the_setting_then_the_locale(environ, configured, expected):
    assert i18n.resolve(environ, configured) == expected


def test_a_message_has_its_placeholders_filled_in_and_a_marked_one_is_left_alone():
    assert _("hello {who}, {n:03d}", who="you", n=7) == "hello you, 007"
    assert _("a {literal} brace stays") == "a {literal} brace stays"  # no keywords: no formatting
    assert N_("later {x}") == "later {x}"


def test_the_brazilian_catalog_is_used_and_english_comes_back(tmp_path, monkeypatch):
    tool = load_compile_messages()
    catalog = tool.parse_po('msgid ""\nmsgstr "Content-Type: text/plain; charset=UTF-8\\n"\n\nmsgid "Saved {label}"\nmsgstr "Salvou {label} ç"\n')
    folder = tmp_path / "pt_BR" / "LC_MESSAGES"
    folder.mkdir(parents=True)
    (folder / "kswap.mo").write_bytes(tool.compile_mo(catalog))
    monkeypatch.setattr(i18n, "LOCALE_DIR", tmp_path)

    assert i18n.use("pt_BR") == "pt_BR" and i18n.current() == "pt_BR"
    assert _("Saved {label}", label="x") == "Salvou x ç"
    assert _("not in the catalog") == "not in the catalog"
    assert i18n.use("en") == "en" and _("Saved {label}", label="x") == "Saved x"


@pytest.mark.parametrize("damage", ["missing", "garbage"])
def test_a_catalog_that_is_missing_or_unreadable_leaves_english_in_place(tmp_path, monkeypatch, damage):
    if damage == "garbage":
        folder = tmp_path / "pt_BR" / "LC_MESSAGES"
        folder.mkdir(parents=True)
        (folder / "kswap.mo").write_bytes(b"this is not a catalog")
    monkeypatch.setattr(i18n, "LOCALE_DIR", tmp_path)
    assert i18n.use("pt_BR") == "en" and _("Saved {label}", label="x") == "Saved x"
