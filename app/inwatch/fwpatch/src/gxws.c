/*
 * gxws.c - JS binding that exposes the dormant native MAS WebSocket client
 * (gx::MasWebsocketClient, "service_websocket") of DT Ultra 4 Pro fw 1.77.1
 * (C191 D2, app.bin sha1 fe1582d317ffc8c7f7d768ab2d76fc0ddbb7c27d) to Glyphix JS.
 *
 * Freestanding Thumb-2 code. Every firmware symbol is an absolute address
 * found by reverse engineering (see ../PATCH_PLAN.md). Built with
 *   clang -target thumbv8m.main-none-eabihf -mcpu=cortex-m33 -Os ...
 * and linked by tools/minilink.py at the address given there (fwpatch/build.sh).
 * Origin: previous run's bindings/src/gxws.c; only the GXWS_WITH_CRYPTO hook was added.
 *
 * JS API (module is registered under the name of the hijacked module record,
 * default "system.test"):
 *   const ws = require('@system.test')            // or import
 *   ws.version                                    -> "gxws-0.1"
 *   h = ws.open(url, headerLines[, maxMsgSize])   -> handle (int) | -1
 *        headerLines: "Authorization:Bearer xxx\r\n" (same "%s:%s\r\n" format the
 *        newer Glyphix runtime uses)
 *   ws.send(h, data[, opcode])                    -> int (MAS rpc result, <0 = error)
 *        data: string (default opcode 1=text) or ArrayBuffer (default opcode 2=binary)
 *   ws.close(h[, code[, reason]])                 -> int
 *   ev = ws.poll(h)  -> undefined | {event, code, opcode, dropped, data}
 *        event: 0..3 as delivered by the phone / native layer (2 = closed, 3 = error)
 *        data : string when opcode==1, ArrayBuffer otherwise; undefined for an empty
 *               non-text event (open, local close): no zero-length ArrayBuffer is made
 *   ws.pending(h)    -> number of queued events
 *   ws.free(h)       -> 0   (call after the close/error event, best after a short grace)
 *
 * Handles: open() returns the state object's address. Every other call checks it before any
 * memory access: 4-byte aligned, inside the same 16 MiB window as a fresh operator-new block
 * (the heap every handle comes from), then magic + self pointer. So poll(0x40000000) or any
 * integer outside the heap window gives -1/undefined instead of a BusFault. Residual: an
 * unmapped address inside the heap's own window could still fault (the heap layout is unknown).
 *
 * With -DGXWS_WITH_CRYPTO (the fwpatch build) this file also pulls in
 * ../../native/crypto_bind.c (unity build) and gxws_module_init adds its
 * methods to the same object:
 *   ws.x25519(scalar AB32, point AB32)            -> AB32 | null
 *   ws.aesgcmSeal(key AB32, nonce AB12, ad, pt)   -> AB(pt+16) | null
 *   ws.aesgcmOpen(key AB32, nonce AB12, ad, ct)   -> AB(ct-16) | 0 (empty pt) | null
 *   ws.random(n 1..4096)                          -> AB(n) TRNG bytes | null
 *   ws.cryptoVersion                              -> "gxcrypto-0.1"
 *
 * Threading: native events are emitted on the MAS message thread (and, for
 * local errors, synchronously on the JS thread). The executor copies the event
 * into a heap node (allocated BEFORE the lock), then, under a short PRIMASK
 * critical section, re-reads the slot guard, checks the state's magic and links
 * the node. free() clears the magic and detaches the queue under the same lock
 * before it disconnects and frees anything, so an executor running concurrently
 * either finishes its enqueue first or sees a dead object. JS drains the list
 * with poll() from a timer. No JS API is ever called off the JS thread.
 */
typedef unsigned int u32;
typedef int s32;
typedef unsigned char u8;
typedef unsigned int size_t;

/* gx::JsValue on 32-bit QuickJS = NaN-boxed uint64 {lo, hi=tag} */
typedef struct { u32 lo; s32 tag; } jsv_t;
#define JS_TAG_INT 0
#define JS_TAG_UNDEFINED 3

/* gx::JsCallContext: {JsVM& vm; (pad); JsValue this; const native_value* args; int argc} */
typedef struct {
    void *vm;
    u32 pad;
    jsv_t self;
    const jsv_t *args;
    s32 argc;
} jsctx_t;

/* gx::String = pointer to StringData {atomic refcnt; u32 length; u32 cap; char data[]} */
typedef struct { u32 ref; u32 len; u32 cap; char data[1]; } gxstrdata_t;
typedef struct { gxstrdata_t *d; } gxstr_t;

/* NotifyResult carried by AbstractWebsocket's Signal2<Notify, NotifyResult> */
typedef struct { s32 code; s32 opcode; gxstr_t data; } notify_result_t;

/* {ptr,len} view taken by MasWebsocketClient::close(int, view*) */
typedef struct { const char *ptr; u32 len; } view_t;

#define FW(addr, type) ((type)(addr))
/* --- firmware entry points (Thumb addresses, |1) --- */
#define fw_newObject        FW(0x102414ab, void (*)(jsv_t *ret, void *vm))
#define fw_setPropertyCstr  FW(0x101c379d, int  (*)(const jsv_t *obj, const char *name, jsv_t *val /* moved */))
#define fw_JsValueFromFn    FW(0x101c31e9, void (*)(jsv_t *self, void (*fn)(jsv_t *, const jsctx_t *)))
#define fw_JsValueFromStr   FW(0x101c3181, void (*)(jsv_t *self, const gxstr_t *s))
#define fw_JsValueDtor      FW(0x101c3285, void (*)(jsv_t *self))
#define fw_toString         FW(0x101c355d, void (*)(gxstr_t *ret, const jsv_t *self))
#define fw_toInt            FW(0x101c3501, s32  (*)(const jsv_t *self))
#define fw_isString         FW(0x10241401, int  (*)(const jsv_t *self))
#define fw_isObject         FW(0x1024140d, int  (*)(const jsv_t *self))
#define fw_arrayBuffer      FW(0x101c396d, u8  *(*)(const jsv_t *self))
#define fw_arrayBufferLen   FW(0x101c3989, size_t (*)(const jsv_t *self))
#define fw_newArrayBuffer   FW(0x101c3c89, void (*)(jsv_t *ret, void *vm, size_t n))
#define fw_StringCstr       FW(0x101e2ffd, void (*)(gxstr_t *self, const char *s))
#define fw_StringInit       FW(0x1021eda7, void (*)(gxstr_t *self, const char *p, size_t n))
#define fw_StringDtor       FW(0x101e301d, void (*)(gxstr_t *self))
#define fw_new              FW(0x1024a87f, void *(*)(size_t n))
#define fw_delete           FW(0x1024a851, void (*)(void *p))
#define fw_memcpy           FW(0x101ede9d, void *(*)(void *d, const void *s, size_t n))
#define fw_SignalConnect    FW(0x10165091, void (*)(void *sig, void *obj, u32 mptr, u32 madj, void *executor))
#define fw_SignalDisconnect FW(0x102141c9, void (*)(void *sig, void *obj, u32 mptr, u32 madj))
#define fw_MasWsCtor        FW(0x101a7731, void *(*)(void *mem))
#define FW_MASWS_SIZE       0x18
#define FW_PRIMOBJ_VTABLE   0x102688c8u
#define fw_PrimObjDtor      FW(0x10213a93, void (*)(void *self))

/* MasWebsocketClient vtable slots (vtable 0x1026d288) */
typedef void (*ws_dtor_t)(void *self);
typedef void (*ws_connect_t)(void *self, const char *url, const char *header);
typedef s32  (*ws_send_t)(void *self, const void *buf, u32 len, s32 opcode);
typedef s32  (*ws_close_t)(void *self, s32 code, const view_t *reason);
typedef void (*ws_setmax_t)(void *self, s32 n);
#define VT(o) (*(void ***)(o))

#define GXWS_MAGIC 0x53575847u /* 'GXWS' */
#define QMAX_NODES 64
#define QMAX_BYTES (200 * 1024)  /* >= 3 Noise messages of 65535 B (+ framing); JS asks for maxMsg 66 KiB */
#define HEAP_WINDOW_SHIFT 24     /* handles must share bits 31..24 with a fresh heap block */

typedef struct node {
    struct node *next;
    s32 ev, code, opcode;
    u32 len;
    u8 data[];
} node_t;

typedef struct {
    /* gx::PrimitiveObject header: must be first (slot guard points here) */
    u32 vptr;
    u32 guard;
    u32 magic;
    u32 self;     /* == own address while alive */
    void *ws;
    node_t *head, *tail;
    u32 count, bytes, dropped;
} st_t;

static inline u32 irq_save(void) {
    u32 r;
    __asm volatile("mrs %0, primask\n cpsid i" : "=r"(r)::"memory");
    return r;
}
static inline void irq_restore(u32 r) { __asm volatile("msr primask, %0" ::"r"(r) : "memory"); }

static void set_int(jsv_t *v, s32 i) { v->lo = (u32)i; v->tag = JS_TAG_INT; }
static void set_undef(jsv_t *v) { v->lo = 0; v->tag = JS_TAG_UNDEFINED; }

static st_t *handle(const jsctx_t *c) {
    if (c->argc < 1) return 0;
    u32 v = (u32)fw_toInt(&c->args[0]);
    if (!v || (v & 3)) return 0;
    /* no memory access unless v lies in the heap's window (see the header comment) */
    void *probe = fw_new(4);
    if (!probe) return 0;
    u32 win = (u32)probe >> HEAP_WINDOW_SHIFT;
    fw_delete(probe);
    if ((v >> HEAP_WINDOW_SHIFT) != win || ((v + sizeof(st_t) - 1) >> HEAP_WINDOW_SHIFT) != win) return 0;
    st_t *s = (st_t *)v;
    if (s->magic != GXWS_MAGIC || s->self != v) return 0;
    return s;
}

/* SignalBase::Slot executor: (Slot*, const void* notify, const void* result) */
static void on_notify(void *slot, const void *p1, const void *p2) {
    const notify_result_t *r = (const notify_result_t *)p2;
    u32 len = r->data.d ? r->data.d->len : 0;
    /* allocate and fill outside the lock (operator new may take a mutex) */
    node_t *n = len <= QMAX_BYTES ? (node_t *)fw_new(sizeof(node_t) + len + 1) : 0;
    if (n) {
        n->next = 0;
        n->ev = *(const u8 *)p1;
        n->code = r->code;
        n->opcode = r->opcode;
        n->len = len;
        if (len) fw_memcpy(n->data, r->data.d->data, len);
        n->data[len] = 0;
    }
    /* guard, liveness and the enqueue in one critical section, serialised with free() */
    u32 k = irq_save();
    u32 guard = *(u32 *)slot;
    st_t *s = guard ? *(st_t **)(guard + 4) : 0;
    if (s && s->magic == GXWS_MAGIC) {
        if (!n || s->count >= QMAX_NODES || s->bytes + len > QMAX_BYTES) {
            s->dropped++;
        } else {
            if (s->tail) s->tail->next = n; else s->head = n;
            s->tail = n;
            s->count++;
            s->bytes += len;
            n = 0;
        }
    }
    irq_restore(k);
    if (n) fw_delete(n); /* dropped, or the socket is gone */
}

static void js_open(jsv_t *ret, const jsctx_t *c) {
    set_int(ret, -1);
    if (c->argc < 1) return;
    st_t *s = (st_t *)fw_new(sizeof(st_t));
    if (!s) return;
    s->vptr = FW_PRIMOBJ_VTABLE; s->guard = 0;
    s->magic = GXWS_MAGIC; s->self = (u32)s; s->head = s->tail = 0; s->count = s->bytes = s->dropped = 0;
    void *mem = fw_new(FW_MASWS_SIZE);
    if (!mem) { fw_delete(s); return; }
    s->ws = fw_MasWsCtor(mem);
    fw_SignalConnect((u8 *)s->ws + 4, s, 0, 0, (void *)on_notify);
    if (c->argc >= 3) ((ws_setmax_t)VT(s->ws)[5])(s->ws, fw_toInt(&c->args[2]));
    gxstr_t url, hdr;
    fw_toString(&url, &c->args[0]);
    if (c->argc >= 2) fw_toString(&hdr, &c->args[1]); else fw_StringCstr(&hdr, "");
    ((ws_connect_t)VT(s->ws)[2])(s->ws, url.d ? url.d->data : "", hdr.d ? hdr.d->data : "");
    fw_StringDtor(&hdr);
    fw_StringDtor(&url);
    set_int(ret, (s32)(u32)s);
}

static void js_send(jsv_t *ret, const jsctx_t *c) {
    set_int(ret, -1);
    st_t *s = handle(c);
    if (!s || c->argc < 2) return;
    const jsv_t *d = &c->args[1];
    s32 op = c->argc >= 3 ? fw_toInt(&c->args[2]) : -1;
    if (fw_isString(d)) {
        gxstr_t t;
        fw_toString(&t, d);
        set_int(ret, ((ws_send_t)VT(s->ws)[3])(s->ws, t.d ? t.d->data : "", t.d ? t.d->len : 0, op < 0 ? 1 : op));
        fw_StringDtor(&t);
    } else {
        u8 *p = fw_arrayBuffer(d);
        u32 n = fw_arrayBufferLen(d);
        if (!p) return;
        set_int(ret, ((ws_send_t)VT(s->ws)[3])(s->ws, p, n, op < 0 ? 2 : op));
    }
}

static void js_close(jsv_t *ret, const jsctx_t *c) {
    set_int(ret, -1);
    st_t *s = handle(c);
    if (!s) return;
    s32 code = c->argc >= 2 ? fw_toInt(&c->args[1]) : 1000;
    gxstr_t r;
    if (c->argc >= 3) fw_toString(&r, &c->args[2]); else fw_StringCstr(&r, "");
    view_t v = { r.d ? r.d->data : "", r.d ? r.d->len : 0 };
    set_int(ret, ((ws_close_t)VT(s->ws)[4])(s->ws, code, &v));
    fw_StringDtor(&r);
}

static void put_int(const jsv_t *o, const char *k, s32 i) {
    jsv_t v; set_int(&v, i);
    fw_setPropertyCstr(o, k, &v);
    fw_JsValueDtor(&v);
}

static void js_poll(jsv_t *ret, const jsctx_t *c) {
    set_undef(ret);
    st_t *s = handle(c);
    if (!s) return;
    u32 k = irq_save();
    node_t *n = s->head;
    if (n) {
        s->head = n->next;
        if (!s->head) s->tail = 0;
        s->count--;
        s->bytes -= n->len;
    }
    irq_restore(k);
    if (!n) return;
    fw_newObject(ret, c->vm);
    put_int(ret, "event", n->ev);
    put_int(ret, "code", n->code);
    put_int(ret, "opcode", n->opcode);
    put_int(ret, "dropped", (s32)s->dropped);
    jsv_t v;
    if (n->opcode == 1) {
        gxstr_t t;
        fw_StringInit(&t, (const char *)n->data, n->len);
        fw_JsValueFromStr(&v, &t);
        fw_StringDtor(&t);
    } else if (n->len == 0) {
        set_undef(&v); /* no js_malloc(ctx, 0): it may return NULL and leave a pending OOM exception */
    } else {
        fw_newArrayBuffer(&v, c->vm, n->len);
        u8 *p = fw_arrayBuffer(&v);
        if (p && n->len) fw_memcpy(p, n->data, n->len);
    }
    fw_setPropertyCstr(ret, "data", &v);
    fw_JsValueDtor(&v);
    fw_delete(n);
}

static void js_pending(jsv_t *ret, const jsctx_t *c) {
    st_t *s = handle(c);
    set_int(ret, s ? (s32)s->count : -1);
}

static void js_free(jsv_t *ret, const jsctx_t *c) {
    set_int(ret, -1);
    st_t *s = handle(c);
    if (!s) return;
    /* 1. dead for on_notify (it checks magic under the same lock) and take the queue */
    u32 k = irq_save();
    s->magic = 0;
    s->self = 0;
    node_t *n = s->head;
    s->head = s->tail = 0;
    s->count = s->bytes = 0;
    irq_restore(k);
    /* 2. then disconnect and free */
    fw_SignalDisconnect((u8 *)s->ws + 4, s, 0, 0);
    ((ws_dtor_t)VT(s->ws)[1])(s->ws); /* deleting dtor: unregisters MAS msg handler, frees 0x18 */
    while (n) { node_t *x = n->next; fw_delete(n); n = x; }
    fw_PrimObjDtor(s); /* clears the guard so stale slots see a dead object */
    fw_delete(s);
    set_int(ret, 0);
}

static void put_fn(const jsv_t *o, const char *k, void (*fn)(jsv_t *, const jsctx_t *)) {
    jsv_t v;
    fw_JsValueFromFn(&v, fn);
    fw_setPropertyCstr(o, k, &v);
    fw_JsValueDtor(&v);
}

#ifdef GXWS_WITH_CRYPTO
void gxws_crypto_register(const void *obj); /* native/crypto_bind.c, included at the end */
#endif

/* JsModule::Data.require: JsValue (*)(JsVM&)  ->  sret in r0, vm in r1 */
__attribute__((used, section(".text.entry")))
void gxws_module_init(jsv_t *ret, void *vm) {
    fw_newObject(ret, vm);
    put_fn(ret, "open", js_open);
    put_fn(ret, "send", js_send);
    put_fn(ret, "close", js_close);
    put_fn(ret, "poll", js_poll);
    put_fn(ret, "pending", js_pending);
    put_fn(ret, "free", js_free);
    gxstr_t s; jsv_t v;
    fw_StringCstr(&s, "gxws-0.1");
    fw_JsValueFromStr(&v, &s);
    fw_StringDtor(&s);
    fw_setPropertyCstr(ret, "version", &v);
    fw_JsValueDtor(&v);
#ifdef GXWS_WITH_CRYPTO
    gxws_crypto_register(ret);
#endif
}

#ifdef GXWS_WITH_CRYPTO
#include "crypto_bind.c" /* -I ../native */
#endif
