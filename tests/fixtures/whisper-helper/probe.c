/* SPDX-License-Identifier: GPL-3.0-or-later */
/* SPDX-FileCopyrightText: 2026 Samuel Ruairí Bullard */
#include "whisper_helper.c"
#include <assert.h>

struct whisper_context { int text_ctx; };
static struct whisper_context model = {.text_ctx = 256};
static int default_ctx = 128;
static const char *expected_prompt;
static bool expected_carry;
static int decode_calls;
static int tokenize_calls;
static volatile int *cancel_during_tokenization;

ggml_abort_callback_t ggml_set_abort_callback(ggml_abort_callback_t callback) {
    return callback;
}

struct whisper_context_params whisper_context_default_params(void) {
    return (struct whisper_context_params){0};
}

struct whisper_context *whisper_init_from_file_with_params(
    const char *path, struct whisper_context_params params
) {
    (void)path;
    (void)params;
    return &model;
}

whisper_vad_params whisper_vad_default_params(void) {
    return (whisper_vad_params){0};
}

struct whisper_full_params whisper_full_default_params(enum whisper_sampling_strategy strategy) {
    assert(strategy == WHISPER_SAMPLING_GREEDY);
    return (struct whisper_full_params){.n_max_text_ctx = default_ctx};
}

int whisper_n_text_ctx(struct whisper_context *ctx) {
    return ctx->text_ctx;
}

int whisper_tokenize(struct whisper_context *ctx, const char *text, whisper_token *tokens, int capacity) {
    assert(ctx == &model);
    tokenize_calls++;
    int n = (int)strlen(text);
    assert(capacity >= n);
    for (int i = 0; i < n; i++) {
        tokens[i] = (unsigned char)text[i] + 1000;
    }
    if (cancel_during_tokenization) {
        whisper_helper_set_abort(cancel_during_tokenization, 1);
    }
    return n;
}

int whisper_full(struct whisper_context *ctx, struct whisper_full_params params,
                 const float *samples, int n_samples) {
    decode_calls++;
    assert(ctx == &model && (n_samples == 0 || samples != NULL));
    assert(params.initial_prompt == NULL);
    int n = (int)strlen(expected_prompt);
    assert(params.prompt_n_tokens == n);
    assert((params.prompt_tokens != NULL) == (n > 0));
    for (int i = 0; i < n; i++) {
        assert(params.prompt_tokens[i] == (unsigned char)expected_prompt[i] + 1000);
    }
    assert(params.carry_initial_prompt == expected_carry);
    assert(params.no_context && params.suppress_nst);
    if (params.abort_callback) {
        assert(!params.abort_callback(params.abort_callback_user_data));
        whisper_helper_set_abort(params.abort_callback_user_data, 1);
        assert(params.abort_callback(params.abort_callback_user_data));
    }
    return 17;
}

static int decode(struct whisper_context *ctx, const float *samples, int n_samples,
                  const char *const *terms, int n_terms, volatile int *flag, bool carry) {
    return whisper_helper_transcribe(ctx, samples, n_samples, "en", false, 1,
                                    "vad.bin", 32, 200, flag, terms, n_terms, carry);
}

static void expect(const char *const *terms, int n_terms, bool carry, const char *packed) {
    expected_prompt = packed;
    expected_carry = carry && packed[0];
    assert(decode(&model, NULL, 0, terms, n_terms, NULL, carry) == 17);
}

static void packing(void) {
    const char *terms[] = {"a", "bc", NULL, "", "b"};
    default_ctx = 6;
    expect(terms, 5, true, " a, b");
    default_ctx = 128;
    model.text_ctx = 12;
    expect(terms, 5, false, " a, b");

    model.text_ctx = 256;
    char fits[48], oversized[49];
    memset(fits, 'x', 47);
    fits[47] = 0;
    memset(oversized, 'y', 48);
    oversized[48] = 0;
    const char *long_terms[] = {oversized, fits, "never-reached"};
    char packed[49] = " ";
    strcat(packed, fits);
    tokenize_calls = 0;
    expect(long_terms, 3, true, packed);
    assert(tokenize_calls == 2);

    expect(NULL, 0, true, "");
    const char *empty[] = {NULL, ""};
    expect(empty, 2, true, "");
    default_ctx = 1;
    expect(terms, 5, true, "");
    default_ctx = INT_MIN;
    expect(terms, 5, true, "");
}

static void invalid_inputs(void) {
    float sample = 0;
    assert(decode(NULL, &sample, 1, NULL, 0, NULL, false) == -1);
    assert(decode(&model, NULL, 1, NULL, 0, NULL, false) == -1);
    assert(decode(&model, &sample, -1, NULL, 0, NULL, false) == -1);
    assert(decode(&model, &sample, 1, NULL, -1, NULL, false) == -1);
    assert(decode(&model, &sample, 1, NULL, 1, NULL, false) == -1);
    assert(decode_calls == 0);
}

static void cancellation(void) {
    int flag = 0;
    const char *terms[] = {"hello"};
    whisper_helper_set_abort(&flag, 1);
    assert(decode(&model, NULL, 0, terms, 1, &flag, true) == -1);
    whisper_helper_set_abort(&flag, 0);
    cancel_during_tokenization = &flag;
    assert(decode(&model, NULL, 0, terms, 1, &flag, true) == -1);
    assert(decode_calls == 0);
    cancel_during_tokenization = NULL;
    whisper_helper_set_abort(&flag, 0);
    expected_prompt = " hello";
    expected_carry = true;
    assert(decode(&model, NULL, 0, terms, 1, &flag, true) == 17);
}

int main(int argc, char **argv) {
    assert(argc == 2);
    if (strcmp(argv[1], "packing") == 0) packing();
    else if (strcmp(argv[1], "invalid") == 0) invalid_inputs();
    else if (strcmp(argv[1], "cancel") == 0) cancellation();
    else return 1;
    return 0;
}
