# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Samuel Ruairí Bullard

"""Ordered text transformations for a completed dictation."""

from collections.abc import Callable, Iterable

TextStage = Callable[[str], str]


def apply_stages(text: str, stages: Iterable[TextStage]) -> str:
    """Stop as soon as a stage suppresses delivery."""
    if text:
        for stage in stages:
            text = stage(text)
            if not text:
                break
    return text
