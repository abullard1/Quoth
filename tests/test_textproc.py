# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Samuel Ruairí Bullard

"""Behaviour of the dictation text pipeline."""

import pytest

from quoth.textproc import apply_stages


def test_stages_receive_the_preceding_result_in_order():
    assert apply_stages("go", (str.upper, lambda s: s + " now")) == "GO now"


@pytest.mark.parametrize("text", ["", "suppress this"])
def test_empty_text_suppresses_every_remaining_stage(text):
    def suppress(s):
        assert s
        return ""

    assert (
        apply_stages(text, (suppress, lambda _: pytest.fail("output suppressed"))) == ""
    )
