/*
 * A thin C shim that lets Quoth's ctypes bindings drive whisper.cpp.
 *
 * whisper_full_default_params() and whisper_full() pass large structs by value.
 * Calling them from ctypes needs a Python copy of each struct's layout, which
 * whisper.h changes between releases, and a stale copy corrupts memory without
 * an error. These wrappers build the structs in C against the header, so Python
 * only ever uses pointer-based functions via ctypes. It also names the check ggml
 * failed in Quoth's crash log, which needs a C callback: ggml calls it mid-abort.
 *
 * Build: see build_helper.sh
 */

#include "whisper.h"
#include "ggml.h"
#include <limits.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <stdatomic.h>
#include <stdbool.h>
#include <unistd.h>

static int abort_log_fd = -1;
static atomic_flag abort_logged = ATOMIC_FLAG_INIT;

/* ggml calls this with "<file>:<line>: <message>" just before it aborts, in place of
 * printing it, so it still goes to stderr. One line goes to the crash log ahead of
 * faulthandler's dump, with only the file's name: its directory is the build
 * machine's and can hold a user's home. */
static void log_abort(const char *message) {
    /* Worker threads can fail the same check at once. The first names it and aborts;
     * the rest wait for that, so none cuts its line or faulthandler's dump short. */
    if (atomic_flag_test_and_set(&abort_logged)) {
        for (;;) {
            pause();
        }
    }
    dprintf(STDERR_FILENO, "%s\n", message);
    const char *file = message;
    for (const char *p = message; *p && *p != ':'; p++) {
        if (*p == '/') {
            file = p + 1;
        }
    }
    dprintf(abort_log_fd, "ggml: %s\n", file);
}

/* Name ggml's failed checks in the crash log open at fd. The hook is process-wide, and
 * setting it also stops ggml from attaching a debugger to print a backtrace. */
void whisper_helper_log_aborts_to(int fd) {
    abort_log_fd = fd;
    ggml_set_abort_callback(log_abort);
}

/* Load a model with whisper's default context params and the given use_gpu.
 * The params struct is returned and passed by value, so it never leaves C. */
struct whisper_context * whisper_helper_init(
    const char *model_path,
    bool use_gpu
) {
    struct whisper_context_params ctx_params = whisper_context_default_params();
    ctx_params.use_gpu = use_gpu;
    return whisper_init_from_file_with_params(model_path, ctx_params);
}

/* The caller owns c_int storage; every access while it is shared is atomic. */
_Static_assert(sizeof(_Atomic int) == sizeof(int) &&
               _Alignof(_Atomic int) == _Alignof(int), "abort flag must fit a C int");

void whisper_helper_set_abort(volatile int *abort_flag, int value) {
    atomic_store_explicit((volatile _Atomic int *)abort_flag, value, memory_order_relaxed);
}

bool whisper_helper_is_aborted(const volatile int *abort_flag) {
    return abort_flag && atomic_load_explicit((const volatile _Atomic int *)abort_flag,
                                             memory_order_relaxed) != 0;
}

/* whisper checks this after each encoder pass and after each decoded token; a
 * set flag makes whisper_full stop there and return non-zero. */
static bool abort_when_flagged(void *user_data) {
    return whisper_helper_is_aborted(user_data);
}

/* Tokenise each complete candidate: punctuation and the leading space also cost
 * tokens. A term that does not fit leaves room for a shorter one later. */
static int pack_terms(
    struct whisper_context *ctx, const char * const *terms, int n_terms,
    const volatile int *abort_flag, int budget, whisper_token **packed_tokens
) {
    char *candidate = NULL;
    size_t accepted_len = 0;
    int n_packed = 0;
    for (int i = 0; i < n_terms && n_packed < budget; i++) {
        if (whisper_helper_is_aborted(abort_flag)) {
            break;
        }
        const char *term = terms[i];
        if (!term || !*term) {
            continue;
        }
        const char *separator = accepted_len ? ", " : " ";
        size_t prefix_len = accepted_len + strlen(separator);
        size_t term_len = strlen(term);
        if (prefix_len > INT_MAX || term_len > INT_MAX - prefix_len) {
            continue;
        }
        size_t cand_len = prefix_len + term_len;
        if (cand_len > SIZE_MAX / sizeof(whisper_token)) {
            continue;
        }
        char *grown = realloc(candidate, cand_len + 1);
        if (!grown) {
            n_packed = -1;
            break;
        }
        candidate = grown;
        memcpy(candidate + accepted_len, separator, prefix_len - accepted_len);
        memcpy(candidate + prefix_len, term, term_len + 1);

        /* A byte per token is the worst case, so sizing the buffer never needs
         * a failing tokenizer probe (which would write to stderr). */
        whisper_token *tokens = malloc(cand_len * sizeof(*tokens));
        if (!tokens) {
            n_packed = -1;
            break;
        }
        int n = whisper_tokenize(ctx, candidate, tokens, (int)cand_len);
        if (n > 0 && n <= budget) {
            accepted_len = cand_len;
            free(*packed_tokens);
            *packed_tokens = tokens;
            n_packed = n;
        } else {
            free(tokens);
        }
    }
    free(candidate);
    return n_packed;
}

/* Transcribe samples in one shot; Python never touches the params struct.
 * Returns whisper_full()'s result, 0 on success.
 *
 * translate: run Whisper's translate task, which only ever outputs English
 * (a Whisper limitation) regardless of the source language.
 *
 * n_threads: when > 0, the CPU thread count, overriding whisper.cpp's default
 * (which caps at 4). It sizes what GGML runs on the CPU: the decoder on every
 * backend but Vulkan, and the whole model on the CPU device.
 *
 * vad_model_path: when non-NULL and non-empty, whisper.cpp runs its built-in
 * Silero VAD from that model file and transcribes only the detected speech,
 * trimming silence that would otherwise cost time and provoke hallucination.
 * NULL or empty disables it. whisper_vad_default_params() returns a struct by
 * value, so it is called here in C, never from ctypes.
 *
 * vad_min_speech_ms: when > 0, the shortest speech segment VAD keeps. The
 * upstream default suits live-stream endpointing; a key-delimited recording
 * needs a smaller value or short words are discarded.
 *
 * vad_speech_pad_ms: when > 0, the audio in ms kept on each side of a speech
 * segment. The upstream default of 30 ms loses short words.
 *
 * abort_flag: when non-NULL, an int the caller may set from any thread to stop
 * the run early on cancellation or shutdown. */
int whisper_helper_transcribe(
    struct whisper_context *ctx,
    const float *samples,
    int n_samples,
    const char *language,
    bool translate,
    int n_threads,
    const char *vad_model_path,
    int vad_min_speech_ms,
    int vad_speech_pad_ms,
    const volatile int *abort_flag,
    const char * const *terms,
    int n_terms,
    bool carry_initial_prompt
) {
    if (!ctx || n_samples < 0 || (n_samples > 0 && samples == NULL) ||
        n_terms < 0 || (n_terms > 0 && terms == NULL)) {
        return -1;
    }
    if (whisper_helper_is_aborted(abort_flag)) {
        return -1;
    }
    struct whisper_full_params params = whisper_full_default_params(WHISPER_SAMPLING_GREEDY);
    if (abort_flag) {
        params.abort_callback           = abort_when_flagged;
        params.abort_callback_user_data = (void *)abort_flag;
    }
    params.print_realtime   = false;
    params.print_progress   = false;
    params.print_timestamps = false;
    params.print_special    = false;
    params.single_segment   = false;
    params.translate        = translate;
    /* Each dictation is an independent utterance, so no cross-utterance token
     * carry-over. It is already the default; pinning it guards an upstream flip. */
    params.no_context       = true;
    /* Suppress non-speech tokens (music/laughter/sound markers) at the logit level,
     * so they never consume decode budget or anchor a hallucination. */
    params.suppress_nst     = true;

    if (n_threads > 0) {
        params.n_threads = n_threads;
    }

    if (vad_model_path && strlen(vad_model_path) > 0) {
        params.vad            = true;
        params.vad_model_path = vad_model_path;
        params.vad_params     = whisper_vad_default_params();
        if (vad_min_speech_ms > 0) {
            params.vad_params.min_speech_duration_ms = vad_min_speech_ms;
        }
        if (vad_speech_pad_ms > 0) {
            params.vad_params.speech_pad_ms = vad_speech_pad_ms;
        }
    }

    /* Forward the language verbatim, including "auto". whisper.cpp treats
     * "auto" (or an empty string) as "detect the language, then transcribe", so
     * passing it through is what makes auto-detect work. Dropping it would leave
     * params.language at whisper's default ("en"), silently forcing English. */
    if (language && strlen(language) > 0) {
        params.language = language;
    }

    whisper_token *packed_tokens = NULL;
    int n_packed = 0;
    if (n_terms > 0) {
        int max_ctx = params.n_max_text_ctx;
        int half_ctx = whisper_n_text_ctx(ctx) / 2;
        /* Reserve one context slot for the previous-text marker. */
        int limit = max_ctx < half_ctx ? max_ctx : half_ctx;
        int budget = limit > 0 ? limit - 1 : 0;
        if (budget > 48) budget = 48;
        n_packed = pack_terms(ctx, terms, n_terms, abort_flag, budget, &packed_tokens);
    }
    if (n_packed < 0 || whisper_helper_is_aborted(abort_flag)) {
        free(packed_tokens);
        return -1;
    }
    params.initial_prompt       = NULL;
    params.prompt_tokens        = packed_tokens;
    params.prompt_n_tokens      = n_packed;
    params.carry_initial_prompt = carry_initial_prompt && n_packed > 0;
    int ret = whisper_full(ctx, params, samples, n_samples);
    free(packed_tokens);
    return ret;
}
