#include <dlfcn.h>
#include <inttypes.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "hegel.h"
#include "lookup.h"

static void *required(void *handle, const char *symbol) {
    void *address = dlsym(handle, symbol);
    if (!address) {
        fprintf(stderr, "missing ABI symbol %s\n", symbol);
        exit(2);
    }
    return address;
}

#define IMPORT(handle, name) ((__typeof__(&name))required(handle, #name))
#define H(name) IMPORT(hegel, hegel_##name)
#define CALL(name, ...) do { \
    if (H(name)(ctx, __VA_ARGS__) != HEGEL_OK) { \
        hegel_string_t reason = H(context_last_error)(ctx); \
        fprintf(stderr, #name " failed: %.*s\n", (int)reason.len, reason.data); \
        return 2; \
    } \
} while (0)

static hegel_string_t text(const char *s) {
    return (hegel_string_t){s, strlen(s)};
}

int main(int argc, char **argv) {
    if (argc != 3 && argc != 4) return 2;
    void *hegel = dlopen(argv[1], RTLD_LOCAL | RTLD_NOW);
    void *blood = dlopen(argv[2], RTLD_LOCAL | RTLD_NOW);
    if (!hegel || !blood || IMPORT(blood, blood_thread_enter)() != 0) return 2;
    __typeof__(&clot_lookup) lookup = IMPORT(blood, clot_lookup);
    __typeof__(&blood_last_trap_code) trap = IMPORT(blood, blood_last_trap_code);
    hegel_context_t *ctx = H(context_new)();
    if (!ctx) return 2;
    hegel_settings_t *settings;
    hegel_string_t none = text("");
    CALL(settings_new, &settings);
    CALL(settings_set_test_cases, settings, 128);
    CALL(settings_set_seed, settings, 3, true);
    CALL(settings_set_database, settings, &none);
    CALL(settings_set_print_blob, settings, true);
    hegel_run_t *run;
    if (argc == 4) {
        CALL(run_start_blob, settings, text(argv[3]), NULL, NULL, &run);
    } else {
        CALL(run_start, settings, NULL, NULL, &run);
    }
    CALL(settings_free, settings);
    hegel_string_t issue = text("resolved root before a nearer installed dependency");
    int cases = 0;
    for (;;) {
        hegel_test_case_t *tc;
        CALL(next_test_case, run, &tc);
        if (!tc) break;
        int64_t depth, shadow, extra;
        hegel_result_t draw = H(generate_integer)(ctx, tc, 0, 12, &depth);
        if (draw == HEGEL_OK) draw = H(generate_integer)(ctx, tc, 0, depth ? depth - 1 : 0, &shadow);
        if (draw == HEGEL_OK) draw = H(generate_integer)(ctx, tc, 0, 1, &extra);
        if (draw == HEGEL_E_STOP_TEST) {
            CALL(mark_complete, tc, HEGEL_STATUS_OVERRUN, NULL, NULL, NULL);
            CALL(test_case_free, tc);
            continue;
        }
        if (draw != HEGEL_OK) return 2;
        uint64_t result = lookup(depth, shadow, extra);
        if (trap() || !result) return 2;
        if (result != (depth ? 2 : 1)) {
            printf("witness %" PRId64 " %" PRId64 " %" PRId64 "\n", depth, shadow, extra);
            CALL(mark_complete, tc, HEGEL_STATUS_INTERESTING, &issue, &issue, &issue);
        } else {
            CALL(mark_complete, tc, HEGEL_STATUS_VALID, NULL, NULL, NULL);
        }
        CALL(test_case_free, tc);
        cases++;
    }
    hegel_run_result_t *report;
    hegel_run_status_t status;
    CALL(run_result, run, &report);
    CALL(run_free, run);
    CALL(run_result_status, report, &status);
    if (status == HEGEL_RUN_STATUS_FAILED && argc == 3) {
        hegel_failure_t *failure;
        const hegel_string_t *blob;
        CALL(run_result_failure, report, 0, &failure);
        CALL(failure_reproduction_blob, failure, &blob);
        if (!blob || !blob->len) return 2;
        printf("replay %.*s\n", (int)blob->len, blob->data);
        CALL(failure_free, failure);
    }
    CALL(run_result_free, report);
    if (H(context_free)(ctx) != HEGEL_OK) return 2;
    IMPORT(blood, blood_thread_leave)();
    printf("cases %d\n", cases);
    if (status == HEGEL_RUN_STATUS_FAILED) return 1;
    return status == HEGEL_RUN_STATUS_PASSED ? 0 : 2;
}
