# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Samuel Ruairí Bullard

"""Exact vocabulary efficacy counts and controls on a labelled corpus."""

import wave

import numpy as np

from scripts import bench_dictionary as bench


def test_scores_count_hits_misses_and_insertions_per_term():
    # Exact cluster-edge segmentation is exercised in test_dictionary.py;
    # this checks how decoded vs reference counts map into hits/misses/insertions.
    assert bench._score(
        "Valkey Valkey Go\u2019s",
        "Valkey Go",
        ("Valkey", "Go"),
    ) == {"hits": 1, "misses": 1, "insertions": 1}


def test_a_bilingual_control_exposes_insertions_from_prompting_the_retry(
    tmp_path, monkeypatch
):
    # VAD retains the English speech but misses the German control. Hints on
    # the retry can introduce a name that the control never mentioned.
    with wave.open(str(tmp_path / "clip.wav"), "wb") as audio:
        audio.setparams((1, 2, 16_000, 0, "NONE", ""))
        audio.writeframes(np.full(1600, 16000, dtype="<i2").tobytes())

    def decode(_self, _samples, _n, language, _translate, vad, *, terms, carry_prompt):
        if vad:
            if language == b"en":
                return "Valkey" if terms else "Vak-Key"
            return ""
        if terms:
            return "Valkey Valkey" if carry_prompt else "Valkey"
        return "Vak-Key" if language == b"en" else "Guten Tag"

    monkeypatch.setattr(bench.WhisperContext, "_run", decode)
    context = bench._ComparisonContext.__new__(bench._ComparisonContext)
    monkeypatch.setattr(bench._ComparisonContext, "_aborted", False)
    context._vad_model_path = "vad.bin"
    corpus = {
        "dictionary": [["Valkey", "Vak-Key"]],
        "clips": [
            {"audio": "clip.wav", "language": "en", "reference": "Install Valkey"},
            {"audio": "clip.wav", "language": "de", "reference": "Guten Tag"},
        ],
    }
    scores = bench._benchmark(context, corpus, tmp_path)
    assert scores["en"]["unhinted"]["misses"] == 1
    assert scores["en"]["aliases_only"]["hits"] == 1
    assert scores["en"]["prompt"]["hits"] == 1
    assert scores["en"]["prompt_and_aliases"]["hits"] == 1
    assert scores["en"]["prompt_on_retry"]["hits"] == 1
    assert scores["de"]["prompt_and_aliases"]["insertions"] == 0
    assert scores["de"]["prompt_on_retry"]["insertions"] == 1
    assert scores["de"]["carry_on_retry"]["insertions"] == 2
