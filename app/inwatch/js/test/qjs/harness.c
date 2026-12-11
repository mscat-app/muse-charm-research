/*
 * qjsrun: a minimal QuickJS host to run the watch bundle on the SAME engine
 * version the watch uses (QuickJS 2021-03-27, built WITHOUT CONFIG_BIGNUM so
 * BigInt is undefined, as on the DT Ultra 4 Pro).
 *
 * Provides only what Glyphix gives an app at the JS level that the relay
 * needs: console.log, setTimeout/clearTimeout/setInterval/clearInterval
 * (real delays), plus test hooks:
 *   __heap()          -> { used, peak, count }  bytes currently allocated by the JS runtime
 *   __heapResetPeak() -> resets the peak to the current usage
 *   __now()           -> monotonic milliseconds (double)
 * At exit it prints "HEAP peak=<bytes> final=<bytes>".
 *
 *   qjsrun script.js [--mem-limit BYTES]
 */
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <unistd.h>
#include <malloc/malloc.h>
#include "quickjs.h"

static size_t g_used, g_peak, g_count;

static void *h_malloc(JSMallocState *s, size_t n) {
    if (s->malloc_limit && s->malloc_size + n > s->malloc_limit) return NULL;
    void *p = malloc(n);
    if (!p) return NULL;
    size_t u = malloc_size(p);
    s->malloc_count++; s->malloc_size += u;
    g_used = s->malloc_size; g_count = s->malloc_count;
    if (g_used > g_peak) g_peak = g_used;
    return p;
}
static void h_free(JSMallocState *s, void *p) {
    if (!p) return;
    s->malloc_count--; s->malloc_size -= malloc_size(p);
    g_used = s->malloc_size; g_count = s->malloc_count;
    free(p);
}
static void *h_realloc(JSMallocState *s, void *p, size_t n) {
    if (!p) return n ? h_malloc(s, n) : NULL;
    if (!n) { h_free(s, p); return NULL; }
    size_t old = malloc_size(p);
    if (s->malloc_limit && s->malloc_size + n - old > s->malloc_limit) return NULL;
    void *q = realloc(p, n);
    if (!q) return NULL;
    s->malloc_size += malloc_size(q) - old;
    g_used = s->malloc_size;
    if (g_used > g_peak) g_peak = g_used;
    return q;
}
static size_t h_usable(const void *p) { return malloc_size(p); }
static const JSMallocFunctions MF = { h_malloc, h_free, h_realloc, h_usable };

static double now_ms(void) {
    struct timespec t; clock_gettime(CLOCK_MONOTONIC, &t);
    return t.tv_sec * 1000.0 + t.tv_nsec / 1e6;
}

typedef struct { int id; double due; double interval; JSValue fn; int live; } Timer;
static Timer *timers; static int ntimers, captimers, nextid = 1;

static JSValue add_timer(JSContext *ctx, int argc, JSValueConst *argv, int repeat) {
    if (argc < 1 || !JS_IsFunction(ctx, argv[0])) return JS_ThrowTypeError(ctx, "not a function");
    double ms = 0; if (argc > 1) JS_ToFloat64(ctx, &ms, argv[1]);
    if (ms < 0 || ms != ms) ms = 0;
    if (ntimers == captimers) { captimers = captimers ? captimers * 2 : 64; timers = realloc(timers, captimers * sizeof(Timer)); }
    Timer *t = &timers[ntimers++];
    t->id = nextid++; t->due = now_ms() + ms; t->interval = repeat ? (ms < 1 ? 1 : ms) : -1;
    t->fn = JS_DupValue(ctx, argv[0]); t->live = 1;
    return JS_NewInt32(ctx, t->id);
}
static JSValue js_setTimeout(JSContext *c, JSValueConst t, int n, JSValueConst *a) { return add_timer(c, n, a, 0); }
static JSValue js_setInterval(JSContext *c, JSValueConst t, int n, JSValueConst *a) { return add_timer(c, n, a, 1); }
static JSValue js_clearTimer(JSContext *ctx, JSValueConst t, int n, JSValueConst *a) {
    int id = 0; if (n > 0) JS_ToInt32(ctx, &id, a[0]);
    for (int i = 0; i < ntimers; i++) if (timers[i].id == id) timers[i].live = 0;
    return JS_UNDEFINED;
}
static JSValue js_log(JSContext *ctx, JSValueConst t, int n, JSValueConst *a) {
    for (int i = 0; i < n; i++) { const char *s = JS_ToCString(ctx, a[i]); if (s) { fputs(i ? " " : "", stdout); fputs(s, stdout); JS_FreeCString(ctx, s); } }
    putchar('\n'); fflush(stdout); return JS_UNDEFINED;
}
static JSValue js_heap(JSContext *ctx, JSValueConst t, int n, JSValueConst *a) {
    JSValue o = JS_NewObject(ctx);
    JS_SetPropertyStr(ctx, o, "used", JS_NewFloat64(ctx, (double)g_used));
    JS_SetPropertyStr(ctx, o, "peak", JS_NewFloat64(ctx, (double)g_peak));
    JS_SetPropertyStr(ctx, o, "count", JS_NewFloat64(ctx, (double)g_count));
    return o;
}
static JSValue js_heapReset(JSContext *ctx, JSValueConst t, int n, JSValueConst *a) { g_peak = g_used; return JS_UNDEFINED; }
static JSValue js_now(JSContext *ctx, JSValueConst t, int n, JSValueConst *a) { return JS_NewFloat64(ctx, now_ms()); }

static int dump_exc(JSContext *ctx) {
    JSValue e = JS_GetException(ctx);
    const char *s = JS_ToCString(ctx, e); printf("EXCEPTION %s\n", s ? s : "?"); if (s) JS_FreeCString(ctx, s);
    JSValue st = JS_GetPropertyStr(ctx, e, "stack");
    const char *ss = JS_ToCString(ctx, st); if (ss) { printf("%s\n", ss); JS_FreeCString(ctx, ss); }
    JS_FreeValue(ctx, st); JS_FreeValue(ctx, e); return 1;
}

int main(int argc, char **argv) {
    if (argc < 2) { fprintf(stderr, "usage: qjsrun script.js [--mem-limit N]\n"); return 2; }
    JSRuntime *rt = JS_NewRuntime2(&MF, NULL);
    for (int i = 2; i + 1 < argc; i++) if (!strcmp(argv[i], "--mem-limit")) JS_SetMemoryLimit(rt, (size_t)atoll(argv[i + 1]));
    JS_SetMaxStackSize(rt, 256 * 1024);
    JSContext *ctx = JS_NewContext(rt);
    JSValue g = JS_GetGlobalObject(ctx), con = JS_NewObject(ctx);
    JS_SetPropertyStr(ctx, con, "log", JS_NewCFunction(ctx, js_log, "log", 1));
    JS_SetPropertyStr(ctx, g, "console", con);
    JS_SetPropertyStr(ctx, g, "setTimeout", JS_NewCFunction(ctx, js_setTimeout, "setTimeout", 2));
    JS_SetPropertyStr(ctx, g, "setInterval", JS_NewCFunction(ctx, js_setInterval, "setInterval", 2));
    JS_SetPropertyStr(ctx, g, "clearTimeout", JS_NewCFunction(ctx, js_clearTimer, "clearTimeout", 1));
    JS_SetPropertyStr(ctx, g, "clearInterval", JS_NewCFunction(ctx, js_clearTimer, "clearInterval", 1));
    JS_SetPropertyStr(ctx, g, "__heap", JS_NewCFunction(ctx, js_heap, "__heap", 0));
    JS_SetPropertyStr(ctx, g, "__heapResetPeak", JS_NewCFunction(ctx, js_heapReset, "__heapResetPeak", 0));
    JS_SetPropertyStr(ctx, g, "__now", JS_NewCFunction(ctx, js_now, "__now", 0));
    JS_FreeValue(ctx, g);
    FILE *f = fopen(argv[1], "rb"); if (!f) { perror(argv[1]); return 2; }
    fseek(f, 0, SEEK_END); long n = ftell(f); rewind(f);
    char *buf = malloc(n + 1); if (fread(buf, 1, n, f) != (size_t)n) return 2; buf[n] = 0; fclose(f);
    int rc = 0;
    JSValue r = JS_Eval(ctx, buf, n, argv[1], JS_EVAL_TYPE_GLOBAL);
    if (JS_IsException(r)) rc = dump_exc(ctx);
    JS_FreeValue(ctx, r); free(buf);
    for (;;) {
        JSContext *c2; int j;
        while ((j = JS_ExecutePendingJob(rt, &c2)) != 0) if (j < 0) rc |= dump_exc(c2);
        int best = -1;
        for (int i = 0; i < ntimers; i++) if (timers[i].live && (best < 0 || timers[i].due < timers[best].due)) best = i;
        if (best < 0) break;
        double w = timers[best].due - now_ms();
        if (w > 0) usleep((useconds_t)(w * 1000));
        Timer t = timers[best];
        JSValue fn = JS_DupValue(ctx, t.fn);
        if (t.interval >= 0) timers[best].due = now_ms() + t.interval;
        else { timers[best].live = 0; }
        JSValue res = JS_Call(ctx, fn, JS_UNDEFINED, 0, NULL);
        if (JS_IsException(res)) rc |= dump_exc(ctx);
        JS_FreeValue(ctx, res); JS_FreeValue(ctx, fn);
        /* compact dead timers */
        int k = 0;
        for (int i = 0; i < ntimers; i++) { if (timers[i].live) timers[k++] = timers[i]; else JS_FreeValue(ctx, timers[i].fn); }
        ntimers = k;
    }
    JSValue bi = JS_GetPropertyStr(ctx, JS_GetGlobalObject(ctx), "BigInt");
    printf("ENGINE BigInt=%s\n", JS_IsUndefined(bi) ? "undefined" : "defined");
    printf("HEAP peak=%zu final=%zu\n", g_peak, g_used);
    return rc;
}
