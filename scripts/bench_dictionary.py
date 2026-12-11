# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Samuel Ruairí Bullard

"""Compare dictionary hints and replacements on a local labelled WAV corpus.

Run `uv run python -m scripts.bench_dictionary corpus.json --model MODEL --vad VAD`.
The JSON contains pairs under "dictionary" and a "clips" list. Each clip has "audio"
(a relative mono 16 kHz PCM16 WAV path), "language" and "reference". Include speech
without dictionary terms in each language to measure unwanted insertions.

    {"dictionary": [["Valkey", "Vak-Key"]],
     "clips": [{"audio": "term.wav", "language": "en", "reference": "Install Valkey"},
               {"audio": "control.wav", "language": "de", "reference": "Guten Tag"}]}

Counts compare occurrences of each exact preferred spelling with the reference.
On a loud VAD miss, prompt_on_retry puts initial tokens into rolling context
(carry_initial_prompt=False). With carry_initial_prompt=True, carry_on_retry keeps a
prefix across decode windows. Whisper v1.9.5 can clear it on a short final window.
"""

import argparse
import json
from collections import Counter, defaultdict
from contextlib import closing
from pathlib import Path

from quoth.dictionary import (
    count_term_matches,
    preferred_terms,
    validate_dictionary,
    vocabulary_stage,
)
from quoth.languages import LANGUAGES
from quoth.whisper import WhisperContext

if __package__:
    from .check_transcription import read_audio
else:
    from check_transcription import read_audio


class _ComparisonContext(WhisperContext):
    _retry_terms: tuple[str, ...] = ()
    _retry_carry: bool = False

    def decode(self, audio, language, terms, *, retry_terms=(), retry_carry=False):
        # Every comparison starts with VAD, so only the loud-empty retry is untrimmed.
        self._retry_terms = retry_terms
        self._retry_carry = retry_carry
        return self.transcribe_buffer(audio, language=language, terms=terms)

    def _run(
        self,
        samples,
        n_samples,
        lang_bytes,
        translate,
        vad_bytes,
        *,
        terms,
        carry_prompt,
    ):
        if vad_bytes is None:
            terms, carry_prompt = self._retry_terms, self._retry_carry
        return super()._run(
            samples,
            n_samples,
            lang_bytes,
            translate,
            vad_bytes,
            terms=terms,
            carry_prompt=carry_prompt,
        )


def _score(text: str, reference: str, terms: tuple[str, ...]) -> Counter:
    result = Counter(hits=0, misses=0, insertions=0)
    for term in terms:
        expected = count_term_matches(reference, term)
        found = count_term_matches(text, term)
        result["hits"] += min(expected, found)
        result["misses"] += max(0, expected - found)
        result["insertions"] += max(0, found - expected)
    return result


def _benchmark(context, corpus: dict, directory: Path) -> dict:
    entries = validate_dictionary(corpus["dictionary"])
    terms = preferred_terms(entries)
    replace = vocabulary_stage(entries)
    totals = defaultdict(lambda: defaultdict(Counter))
    languages = {code for _, code in LANGUAGES}
    for clip in corpus["clips"]:
        language = clip["language"]
        if language not in languages:
            raise ValueError("Unknown corpus language")
        audio = read_audio(str(directory / clip["audio"]))
        reference = clip["reference"]
        baseline = context.decode(audio, language, ())
        hinted = context.decode(audio, language, terms)
        for mode, text in (
            ("unhinted", baseline),
            ("aliases_only", replace(baseline)),
            ("prompt", hinted),
            ("prompt_and_aliases", replace(hinted)),
            (
                "prompt_on_retry",
                context.decode(audio, language, terms, retry_terms=terms),
            ),
            (
                "carry_on_retry",
                context.decode(
                    audio, language, terms, retry_terms=terms, retry_carry=True
                ),
            ),
        ):
            totals[language][mode].update(_score(text, reference, terms))
    return totals


def main() -> None:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("corpus", type=Path)
    parser.add_argument("--model", required=True)
    parser.add_argument("--vad", required=True)
    args = parser.parse_args()
    corpus = json.loads(args.corpus.read_text(encoding="utf-8"))
    with closing(
        _ComparisonContext(args.model, device="CPU", vad_model_path=args.vad)
    ) as context:
        totals = _benchmark(context, corpus, args.corpus.parent)
    print(json.dumps(totals, sort_keys=True, indent=2))


if __name__ == "__main__":
    main()
