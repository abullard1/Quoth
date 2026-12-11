/* SPDX-License-Identifier: GPL-3.0-or-later */
/* SPDX-FileCopyrightText: 2026 Samuel Ruairí Bullard */
#pragma once
#include <stdbool.h>

typedef void (*ggml_abort_callback_t)(const char *);
typedef bool (*ggml_abort_callback)(void *);
ggml_abort_callback_t ggml_set_abort_callback(ggml_abort_callback_t callback);
