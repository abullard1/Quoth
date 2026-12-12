# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Samuel Ruairí Bullard

"""Local vocabulary hints and whole-term spelling replacements."""

import unicodedata
from collections import defaultdict
from collections.abc import Callable, Iterable, Iterator, Sequence
from dataclasses import dataclass, field

from quoth.textproc import TextStage

MAX_ENTRIES = 128
MAX_FIELD_LENGTH = 96
MAX_LIST_LENGTH = 32_768
# Bound raw input before splitting and NFC canonical ordering while still accepting
# decomposed spellings and surrounding whitespace near MAX_FIELD_LENGTH.
_MAX_RAW_FIELD_LENGTH = 1024

_JOINERS = ("\u200c", "\u200d")
_CONNECTORS = ("-", "'", "\u2019", "\u2010", "\u2011")
# Characters whose Unicode category is Letter/Symbol yet render blank.
_INVISIBLE_FILLERS = frozenset({"\u3164", "\u115f", "\u1160", "\uffa0", "\u2800"})
# UAX #29 Prepend signs (such as U+0600) attach to the following base character.
_PREPEND = frozenset(
    (*range(0x0600, 0x0606), 0x06DD, 0x070F, 0x0890, 0x0891, 0x08E2, 0x110BD, 0x110CD)
)
# Assigned Extended_Pictographic code points outside General Category So (UAX #29 GB11).
_EXTRA_PICTOGRAPHIC = frozenset(
    {
        0x203C,
        0x2049,
        0x2139,
        0x2194,
        0x25FB,
        0x25FC,
        0x25FD,
        0x25FE,
        0x2934,
        0x2935,
        0x3030,
        0x303D,
    }
)


@dataclass(frozen=True)
class DictionaryEntry:
    preferred: str = field(repr=False)
    heard_as: str = field(default="", repr=False)


@dataclass(frozen=True)
class DictionaryEvaluation:
    entries: tuple[DictionaryEntry, ...]
    rejected: int


def caseless_key(text: str) -> str:
    """Return the Unicode canonical caseless key (D145) using stdlib unicodedata."""
    return unicodedata.normalize("NFD", unicodedata.normalize("NFD", text).casefold())


def entries_to_pairs(entries: Sequence[DictionaryEntry]) -> list[tuple[str, str]]:
    """Return entries as `(preferred, heard_as)` pairs for GSettings storage."""
    return [(entry.preferred, entry.heard_as) for entry in entries]


def _normalize_field(value: str) -> str:
    if not isinstance(value, str):
        raise ValueError("Dictionary fields must be strings")
    if len(value) > _MAX_RAW_FIELD_LENGTH:
        raise ValueError("Dictionary field is too long")
    if any(
        unicodedata.category(c) in {"Cc", "Cf", "Cs", "Zl", "Zp"}
        and c not in ("\t", *_JOINERS)
        for c in value
    ):
        raise ValueError("Dictionary fields contain a prohibited character")
    normalized = unicodedata.normalize("NFC", " ".join(value.split()))
    if len(normalized) > MAX_FIELD_LENGTH:
        raise ValueError("Dictionary field is too long")
    if normalized and not any(
        unicodedata.category(c)[0] in "LNPS" and c not in _INVISIBLE_FILLERS
        for c in normalized
    ):
        raise ValueError("Dictionary fields need a visible character")
    return normalized


def _evaluate(raw_entries: Iterable, *, strict: bool) -> DictionaryEvaluation:
    """Validate rows in order, either raising on the first error or counting skips."""
    entries: list[DictionaryEntry] = []
    rejected = 0
    spellings: set[str] = set()
    hints_only: set[str] = set()
    aliases: set[str] = set()
    for pair in raw_entries:
        try:
            if len(entries) >= MAX_ENTRIES:
                raise ValueError("Too many dictionary entries")
            if not isinstance(pair, (list, tuple)) or len(pair) != 2:
                raise ValueError("Dictionary entries must be pairs")
            preferred, heard_as = map(_normalize_field, pair)
            if not preferred:
                raise ValueError("A preferred spelling is required")
            spelling, alias = caseless_key(preferred), caseless_key(heard_as)
            if spelling in hints_only or (not alias and spelling in spellings):
                raise ValueError("Duplicate hint-only entry")
            if alias == spelling or alias in spellings or spelling in aliases:
                raise ValueError("Alias conflicts with a preferred spelling")
            if alias in aliases:
                raise ValueError("Duplicate alias")
        except ValueError:
            if strict:
                raise
            rejected += 1
            continue
        entries.append(DictionaryEntry(preferred, heard_as))
        spellings.add(spelling)
        if alias:
            aliases.add(alias)
        else:
            hints_only.add(spelling)
    return DictionaryEvaluation(tuple(entries), rejected)


def validate_dictionary(raw_entries: Iterable) -> tuple[DictionaryEntry, ...]:
    """Normalise a dictionary for storage, refusing the first invalid row."""
    return _evaluate(raw_entries, strict=True).entries


def evaluate_dictionary(raw_entries: Iterable) -> DictionaryEvaluation:
    """Keep valid rows in order when another settings writer supplies invalid ones."""
    return _evaluate(raw_entries, strict=False)


def prepare_term_list(
    entries: Sequence[DictionaryEntry], text: str
) -> tuple[tuple[DictionaryEntry, ...], int]:
    """Prepare one atomic addition of newline-separated hints, counting repeats."""
    if len(text) > MAX_LIST_LENGTH:
        raise ValueError("List is too long")
    seen = {caseless_key(entry.preferred) for entry in entries}
    pairs = entries_to_pairs(entries)
    repeated = 0
    for line in text.replace("\r\n", "\n").split("\n"):
        term = _normalize_field(line)
        if not term:
            continue
        key = caseless_key(term)
        if key in seen:
            repeated += 1
        else:
            pairs.append((term, ""))
            seen.add(key)
            if len(pairs) > MAX_ENTRIES:
                break
    return validate_dictionary(pairs)[len(entries) :], repeated


def preferred_terms(entries: Sequence[DictionaryEntry]) -> tuple[str, ...]:
    """Return distinct preferred spellings in order for Whisper's prompt."""
    seen: set[str] = set()
    terms: list[str] = []
    for entry in entries:
        key = caseless_key(entry.preferred)
        if key not in seen:
            seen.add(key)
            terms.append(entry.preferred)
    return tuple(terms)


type _Cluster = tuple[int, int, str]


def _is_regional_indicator(cp: int) -> bool:
    return 0x1F1E6 <= cp <= 0x1F1FF


def _is_pictographic(char: str) -> bool:
    cp = ord(char)
    category = unicodedata.category(char)
    return (
        (category == "So" and not _is_regional_indicator(cp))
        or cp in _EXTRA_PICTOGRAPHIC
        or (category == "Cn" and (0x1F000 <= cp <= 0x1FAFF or 0x1FC00 <= cp <= 0x1FFFD))
    )


def _is_extend(char: str) -> bool:
    cp = ord(char)
    return (
        unicodedata.category(char)[0] == "M"
        or 0x1F3FB <= cp <= 0x1F3FF
        or 0xFE00 <= cp <= 0xFE0F
        or 0xE0020 <= cp <= 0xE007F
        or 0xE0100 <= cp <= 0xE01EF
        or char == "\u200d"
    )


def _hangul_part(cp: int) -> str:
    if 0x1100 <= cp <= 0x115F or 0xA960 <= cp <= 0xA97C:
        return "L"
    if 0x1160 <= cp <= 0x11A7 or 0xD7B0 <= cp <= 0xD7C6:
        return "V"
    if 0x11A8 <= cp <= 0x11FF or 0xD7CB <= cp <= 0xD7FB:
        return "T"
    if 0xAC00 <= cp <= 0xD7A3:
        return "LV" if (cp - 0xAC00) % 28 == 0 else "LVT"
    return ""


def _hangul_join(prev_cp: int, next_cp: int) -> bool:
    left, right = _hangul_part(prev_cp), _hangul_part(next_cp)
    return (
        (left == "L" and right in {"L", "V", "LV", "LVT"})
        or (left in {"LV", "V"} and right in {"V", "T"})
        or (left in {"LVT", "T"} and right == "T")
    )


def _clusters(text: str) -> list[_Cluster]:
    """Split text into character clusters with source offsets for boundary checks.

    Covers the UAX #29 subset needed for whole-term matching: CRLF, Prepend signs,
    Regional Indicator pairs, Hangul syllables, Extend marks and emoji tag sequences,
    and emoji ZWJ sequences (GB11).
    """
    clusters: list[_Cluster] = []
    n = len(text)
    i = 0
    while i < n:
        start = i
        if text[i] == "\r" and i + 1 < n and text[i + 1] == "\n":
            i += 2
            clusters.append((start, i, text[start:i]))
            continue
        while i < n and ord(text[i]) in _PREPEND:
            i += 1
        if i == n:
            clusters.append((start, i, text[start:i]))
            break
        base = text[i]
        if _is_regional_indicator(ord(base)):
            i += 1
            if i < n and _is_regional_indicator(ord(text[i])):
                i += 1
        else:
            i += 1
            while i < n and _hangul_join(ord(text[i - 1]), ord(text[i])):
                i += 1
        while i < n and _is_extend(text[i]):
            is_zwj = text[i] == "\u200d"
            i += 1
            # Only join across ZWJ inside Extended_Pictographic sequences (GB11), so
            # a ZWJ never swallows a space or an ordinary word letter after it.
            if (
                is_zwj
                and i < n
                and _is_pictographic(base)
                and _is_pictographic(text[i])
            ):
                i += 1
        clusters.append((start, i, text[start:i]))
    return clusters


def _cluster_base(cluster: str) -> str:
    for char in cluster:
        if ord(char) not in _PREPEND:
            return char
    return cluster[0]


def _is_word_cluster(cluster: str) -> bool:
    base = _cluster_base(cluster)
    category = unicodedata.category(base)
    return (
        base in _JOINERS
        or category[0] in "LMN"
        or category == "Pc"
        or 0x1F3FB <= ord(base) <= 0x1F3FF
    )


def _is_boundary(
    clusters: list[_Cluster],
    inside_idx: int,
    step: int,
    *,
    allow_connector: bool = False,
) -> bool:
    """Return whether the edge one `step` (-1 or +1) from `inside_idx` ends a term."""
    outside_idx = inside_idx + step
    if not 0 <= outside_idx < len(clusters):
        return True
    outside = clusters[outside_idx][2]
    if _is_word_cluster(outside):
        return False
    if allow_connector:
        return True
    beyond_idx = outside_idx + step
    return not (
        _cluster_base(outside) in _CONNECTORS
        and _is_word_cluster(clusters[inside_idx][2])
        and 0 <= beyond_idx < len(clusters)
        and _is_word_cluster(clusters[beyond_idx][2])
    )


def _index_terms(
    terms: Iterable[tuple[str, str | None]], key_fn: Callable[[str], str]
) -> dict[str, list[tuple[str, str | None]]]:
    """Bucket normalised needles by their first character, longest first."""
    buckets: dict[str, list[tuple[str, str | None]]] = defaultdict(list)
    for term, replacement in terms:
        needle = "".join(key_fn(cluster) for _, _, cluster in _clusters(term))
        if needle:
            buckets[needle[0]].append((needle, replacement))
    for bucket in buckets.values():
        bucket.sort(key=lambda pair: len(pair[0]), reverse=True)
    return buckets


def _matches(
    text: str, terms: Iterable[tuple[str, str | None]], *, fold: bool
) -> Iterator[tuple[int, int, str]]:
    key_fn = caseless_key if fold else lambda c: unicodedata.normalize("NFC", c)
    buckets = _index_terms(terms, key_fn)
    if not buckets:
        return

    clusters = _clusters(text)
    keys = [key_fn(cluster) for _, _, cluster in clusters]
    searchable = "".join(keys)
    # Only cluster edges have a source offset. A match cannot split a folded
    # sharp s or leave a combining mark behind.
    offsets = [0]
    for part in keys:
        offsets.append(offsets[-1] + len(part))
    edges = {offset: i for i, offset in enumerate(offsets)}

    i = 0
    protected_until = 0
    while i < len(clusters):
        if i > 0 and _is_word_cluster(clusters[i - 1][2]):
            i += 1
            continue
        offset = offsets[i]
        for needle, replacement in buckets.get(searchable[offset], ()):
            if replacement is not None and i < protected_until:
                continue
            end = edges.get(offset + len(needle))
            if end is None or not searchable.startswith(needle, offset):
                continue
            # Preferred-spelling guards (`replacement is None`) still protect names
            # attached to a possessive or hyphenated affix, while aliases require
            # strict boundaries on both sides.
            allow_connector = replacement is None
            if _is_boundary(
                clusters, i, -1, allow_connector=allow_connector
            ) and _is_boundary(clusters, end - 1, 1, allow_connector=allow_connector):
                if replacement is None:
                    # Step by one cluster so an overlapping preferred spelling
                    # starting inside this guard can extend protection.
                    protected_until = max(protected_until, end)
                    i += 1
                else:
                    yield clusters[i][0], clusters[end - 1][1], replacement
                    i = end
                break
        else:
            i += 1


def apply_aliases(text: str, entries: Sequence[DictionaryEntry]) -> str:
    """Replace the longest whole alias once, copying unmatched text verbatim."""
    aliases = [(entry.heard_as, entry.preferred) for entry in entries if entry.heard_as]
    if not aliases:
        return text
    # Guard complete preferred spellings so a shorter alias cannot rewrite them
    # (for example, ("Acme Cloud", "Acme") on "Acme Cloud" or "Acme Cloud's").
    # Aliases come first so explicit whole-term rewrites still win on ties.
    terms: list[tuple[str, str | None]] = [
        *aliases,
        *((entry.preferred, None) for entry in entries),
    ]
    parts: list[str] = []
    last = 0
    for start, end, replacement in _matches(text, terms, fold=True):
        parts.extend((text[last:start], replacement))
        last = end
    return "".join((*parts, text[last:]))


def vocabulary_stage(entries: Sequence[DictionaryEntry]) -> TextStage:
    """Build a text stage that applies alias replacements from `entries`."""
    return lambda text: apply_aliases(text, entries)


def count_term_matches(text: str, term: str) -> int:
    """Count case-sensitive whole terms at the same edges as spelling replacements."""
    return sum(1 for _ in _matches(text, [(term, "")], fold=False))
