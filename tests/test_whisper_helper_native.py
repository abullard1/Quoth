# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Samuel Ruairí Bullard

"""Inspect the live prompt and cancellation callback at the native decode boundary."""

import shutil
import subprocess
from pathlib import Path

import pytest


@pytest.fixture(scope="module")
def probe(tmp_path_factory):
    compiler = shutil.which("cc") or shutil.which("gcc") or shutil.which("clang")
    if compiler:
        command = [compiler]
    elif zig := shutil.which("zig"):
        command = [zig, "cc"]
    else:
        pytest.skip("no C compiler in PATH")
    tests = Path(__file__).resolve().parent
    stub = tests / "fixtures" / "whisper-helper"
    binary = tmp_path_factory.mktemp("whisper-helper") / "probe"
    subprocess.run(
        [
            *command,
            "-std=c11",
            "-D_POSIX_C_SOURCE=200809L",
            "-O2",
            "-UNDEBUG",
            "-Wall",
            "-Wextra",
            "-Werror",
            "-I",
            tests.parent / "lib",
            "-I",
            stub,
            stub / "probe.c",
            "-o",
            binary,
        ],
        check=True,
    )
    return binary


def test_only_complete_terms_within_the_context_budget_reach_decode(probe):
    subprocess.run([probe, "packing"], check=True)


def test_invalid_pointers_and_counts_are_refused_before_decode(probe):
    subprocess.run([probe, "invalid"], check=True)


def test_cancellation_before_or_during_packing_skips_decode(probe):
    subprocess.run([probe, "cancel"], check=True)
