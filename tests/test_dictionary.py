# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Samuel Ruairí Bullard

"""Vocabulary validation, prompt order and whole-term replacement."""

import pytest

from quoth.dictionary import (
    DictionaryEntry,
    apply_aliases,
    count_term_matches,
    evaluate_dictionary,
    preferred_terms,
    prepare_term_list,
    validate_dictionary,
    vocabulary_stage,
)


def test_shared_preferred_spellings_make_one_ordered_hint():
    entries = validate_dictionary(
        [(" Cafe\u0301\t API ", "cafe api"), ("Go", ""), ("Café API", "coffee api")]
    )
    assert preferred_terms(entries) == ("Café API", "Go")
    assert entries[0] == DictionaryEntry("Café API", "cafe api")


@pytest.mark.parametrize(
    "bad", ["\n", "\r", "\x00", "\u200b", "\ud800", "\u2028", "\u2029", "x" * 97]
)
@pytest.mark.parametrize("field", [0, 1])
def test_prohibited_characters_and_overlong_fields_are_refused(bad, field):
    pair = ["private spelling", "private alias"]
    pair[field] += bad
    with pytest.raises(ValueError, match="Dictionary field") as error:
        validate_dictionary([pair])
    assert "private" not in str(error.value)


@pytest.mark.parametrize(
    "invisible",
    [
        "\u200c",
        "\u200d",
        "\u0301",
        "\u3164",
        "\u115f",
        "\u1160",
        "\uffa0",
        "\u2800",
        "\u034f",
        "\ufe0f",
        "\U000e0100",
    ],
)
@pytest.mark.parametrize("field", [0, 1])
def test_each_nonempty_field_needs_a_visible_character(invisible, field):
    pair = ["go", "gone"]
    pair[field] = invisible
    with pytest.raises(ValueError, match="visible character"):
        validate_dictionary([pair])


@pytest.mark.parametrize(
    ("pair", "message"),
    [
        (("New", ""), "Duplicate hint-only"),
        (("Word", "new"), "Alias conflicts with a preferred"),
        (("OLD", ""), "Alias conflicts with a preferred"),
        (("Word", "WORD"), "Alias conflicts with a preferred"),
        (("Word", "OLD"), "Duplicate alias"),
        (("  ", ""), "preferred spelling is required"),
        (("Go", 1), "must be strings"),
        ("xy", "must be pairs"),
    ],
)
def test_invalid_rows_are_refused_on_write_and_skipped_on_read(pair, message):
    rows = [("New", "old"), pair, ("Last", "")]
    with pytest.raises(ValueError, match=message):
        validate_dictionary(rows)
    evaluation = evaluate_dictionary(rows)
    assert evaluation.entries == (
        DictionaryEntry("New", "old"),
        DictionaryEntry("Last"),
    )
    assert evaluation.rejected == 1


@pytest.mark.parametrize("aliases", [("", "golang"), ("golang", "")])
def test_a_hint_only_spelling_cannot_share_an_alias_row(aliases):
    rows = [("Go", alias) for alias in aliases]
    with pytest.raises(ValueError, match="Duplicate hint-only"):
        validate_dictionary(rows)
    evaluation = evaluate_dictionary(rows)
    assert evaluation.entries == (DictionaryEntry(*rows[0]),)
    assert evaluation.rejected == 1


@pytest.mark.parametrize(
    ("alias", "equivalent"),
    [
        ("\u0390", "\u0399\u0308\u0301"),
        ("Straße", "STRASSE"),
        ("Café", "Cafe\u0301"),
        ("한", "\u1112\u1161\u11ab"),
    ],
)
@pytest.mark.parametrize("reverse", [False, True])
def test_caseless_equivalents_match_and_conflict(alias, equivalent, reverse):
    if reverse:
        alias, equivalent = equivalent, alias
    rows = [("First", alias), ("Second", equivalent)]
    entries = validate_dictionary(rows[:1])
    assert apply_aliases(equivalent, entries) == "First"
    with pytest.raises(ValueError, match="Duplicate alias"):
        validate_dictionary(rows)
    assert evaluate_dictionary(rows).entries == entries


def test_only_the_first_128_valid_rows_fit():
    rows = [("a" * 96, "")] + [(str(i), "") for i in range(128)]
    with pytest.raises(ValueError, match="Too many dictionary entries"):
        validate_dictionary(rows)
    result = evaluate_dictionary(rows)
    assert result.entries == validate_dictionary(rows[:128])
    assert result.rejected == 1


def test_longest_whole_alias_wins_without_rescanning_replacements():
    stage = vocabulary_stage(
        [DictionaryEntry("X", "red"), DictionaryEntry("red", "red fox")]
    )
    assert stage("red fox, RED!") == "red, X!"
    assert vocabulary_stage([DictionaryEntry("red")])("RED") == "RED"


@pytest.mark.parametrize(
    ("entries", "text", "expected"),
    [
        (
            [DictionaryEntry("Acme Cloud", "Acme")],
            "Acme Cloud and Acme",
            "Acme Cloud and Acme Cloud",
        ),
        (
            [DictionaryEntry("Acme Cloud", "Cloud")],
            "Acme Cloud and Cloud",
            "Acme Cloud and Acme Cloud",
        ),
        (
            [DictionaryEntry("New Acme Cloud", "Acme")],
            "New Acme Cloud and Acme",
            "New Acme Cloud and New Acme Cloud",
        ),
        (
            [DictionaryEntry("Acme Cloud", ""), DictionaryEntry("Beta", "Acme")],
            "Acme Cloud and Acme",
            "Acme Cloud and Beta",
        ),
        (
            [DictionaryEntry("Foo", "Bar"), DictionaryEntry("Bar", "Baz")],
            "Foo, Bar, Baz",
            "Foo, Foo, Bar",
        ),
    ],
)
def test_complete_preferred_spellings_are_not_rewritten_by_shorter_aliases(
    entries, text, expected
):
    assert apply_aliases(text, entries) == expected


@pytest.mark.parametrize(
    ("alias", "text", "expected"),
    [
        ("café", "CAFE\u0301 Vak-Key\u0301", "X Vak-Key\u0301"),
        ("strasse", "Straße (STRASSE)", "X (X)"),
        ("s", "ß", "ß"),
        ("\u0662\u0663", "\u0600\u0661\u0662\u0663", "\u0600\u0661\u0662\u0663"),
        ("go", "a\u0600-go", "a\u0600-go"),
        ("vak", "q\u0301-vak vak", "q\u0301-vak X"),
        ("Vak-Key", "pre\u0301-Vak-Key", "pre\u0301-Vak-Key"),
        (
            "vak",
            "vak\u2011key Vak\u2010key vak\u2019s",
            "vak\u2011key Vak\u2010key vak\u2019s",
        ),
        ("روم", "می\u200cروم", "می\u200cروم"),
        ("می\u200cروم", "(می\u200cروم)", "(X)"),
        ("👩", "👩\u200d💻 👩🏽 👩", "👩\u200d💻 👩🏽 X"),
        ("🇩", "🇩🇪 🇩", "🇩🇪 X"),
        ("🏽", "🏽 👩🏽", "X 👩🏽"),
        ("👧", "👨‍👩‍👧‍👦", "👨‍👩‍👧‍👦"),
        ("👨‍👩‍👧‍👦", "(👨‍👩‍👧‍👦)", "(X)"),
        ("go", "go-\u0301on on-\u0301go", "go-\u0301on on-\u0301go"),
        ("\u1112\u1161\u11ab", "한", "X"),
        ("💻", "👩\u200d💻", "👩\u200d💻"),
        ("key", "a_key key2 key's (KEY)", "a_key key2 key's (X)"),
        ("go", "a\r\ngo", "a\r\nX"),
        ("go", "\u0600", "\u0600"),
    ],
)
def test_only_complete_cluster_bounded_aliases_are_replaced(alias, text, expected):
    assert apply_aliases(text, [DictionaryEntry("X", alias)]) == expected


@pytest.mark.parametrize(
    ("text", "term", "hits"),
    [
        ("Go\u0301 Go\u2019s Go go", "Go", 1),
        ("(c++) c++", "c++", 2),
        ("Cafe\u0301 CAFÉ", "Café", 1),
        ("한", "\u1112\u1161\u11ab", 1),
        ("\u1112\u1161\u11ab", "한", 1),
        ("anything", "", 0),
    ],
)
def test_term_counts_use_exact_case_and_whole_cluster_edges(text, term, hits):
    assert count_term_matches(text, term) == hits


def test_a_term_list_counts_canonical_repeats_and_preserves_existing_aliases():
    existing = validate_dictionary([("Straße", "street")])
    additions, repeated = prepare_term_list(
        existing, "STRASSE\r\nCafe\u0301\n  CAFÉ  \n\n"
    )
    assert additions == (DictionaryEntry("Café"),)
    assert repeated == 2


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("second\nSTREET", "Alias conflicts"),
        ("second\nprivate\u200b", "prohibited character"),
        ("\n".join(str(i) for i in range(128)), "Too many dictionary entries"),
    ],
)
def test_a_term_list_refuses_a_conflict_invalid_field_or_overflow_as_one(text, message):
    existing = validate_dictionary([("First", "street")])
    with pytest.raises(ValueError, match=message):
        prepare_term_list(existing, text)
