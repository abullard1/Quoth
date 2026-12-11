/* SPDX-License-Identifier: GPL-3.0-or-later */
/* SPDX-FileCopyrightText: 2026 Samuel Ruairí Bullard */
#pragma once
#include "ggml.h"
#include <stdint.h>

/* Only the v1.9.5 fields used by the shim participate in the test decode. */
typedef int32_t whisper_token;
struct whisper_context;
struct whisper_context_params { bool use_gpu; };
typedef struct whisper_vad_params {
    int min_speech_duration_ms;
    int speech_pad_ms;
} whisper_vad_params;
enum whisper_sampling_strategy { WHISPER_SAMPLING_GREEDY, WHISPER_SAMPLING_BEAM_SEARCH };

struct whisper_full_params {
    int n_threads, n_max_text_ctx;
    bool translate, no_context, single_segment, print_special;
    bool print_progress, print_realtime, print_timestamps, suppress_nst;
    const char *initial_prompt;
    bool carry_initial_prompt;
    const whisper_token *prompt_tokens;
    int prompt_n_tokens;
    const char *language;
    ggml_abort_callback abort_callback;
    void *abort_callback_user_data;
    bool vad;
    const char *vad_model_path;
    whisper_vad_params vad_params;
};

struct whisper_context_params whisper_context_default_params(void);
struct whisper_context *whisper_init_from_file_with_params(
    const char *path, struct whisper_context_params params);
struct whisper_vad_params whisper_vad_default_params(void);
struct whisper_full_params whisper_full_default_params(enum whisper_sampling_strategy strategy);
int whisper_n_text_ctx(struct whisper_context *ctx);
int whisper_tokenize(struct whisper_context *ctx, const char *text, whisper_token *tokens, int capacity);
int whisper_full(struct whisper_context *ctx, struct whisper_full_params params,
                 const float *samples, int n_samples);
