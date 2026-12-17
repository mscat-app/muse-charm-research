/*
 * romstub.c - ROM-only eMMC read stub for the ATS3085S ("leopard") boot ROM ADFU.
 *
 * Fallback for a private note 1.4b: read the boot eMMC without the vendor loader adfus_u.bin.
 *
 * How it is used (host side: host_session.py):
 *   1. host writes this image to RS_CODE_BASE with ROM CBW 0xCD/0x13 (RAM write) and reads it back
 *      with 0xCD/0x93 to verify it;
 *   2. host writes struct rs_params (op, lba, count, chunk, seq) to RS_PARAM with 0xCD/0x13;
 *   3. host sends ROM CBW 0xCD/0x20 (run) with entry RS_CODE_BASE|1. The ROM answers the CSW from
 *      its USB interrupt handler, stores the entry at 0x2ff60aac and sets 0x2ff60ab1 = 0xff
 *      (BROM 0x1174..0x1198);
 *   4. the ROM main loop (BROM 0x19d6) sees 0xff and calls p_launch(5, entry, 0) = `bl 0x220`,
 *      and 0x220 is `bx r1`, so this function runs with LR = 0x19f3 on the current stack;
 *   5. this function reads the sectors through p_brom_card_read (API slot [0x188+0xc]) with the
 *      USB interrupt masked (the ROM's RAM-read handler 0x8b8 and card_read share the DMA channel
 *      at 0x4001c100), writes the result block, clears 0x2ff60ab1 and returns;
 *   6. back at 0x19f2 the ROM loop feeds the watchdog, sees 0x2ff60ab1 != 0xff and keeps serving
 *      USB; the pending 0xCD/0x93 reads of RS_PARAM and RS_BUF are answered now.
 *
 * Read-only by construction: the only storage access is p_brom_card_read (CMD18/CMD12 in BROM
 * 0x1a90). The only MMIO this code writes is WD_CTL (feed 0x1d; 0x5f only for RS_OP_RESET).
 * It writes RAM only inside RS_PARAM and RS_BUF (and the ROM's run flag byte, see below). READ first
 * fills the part of RS_BUF it will use with RS_POISON ^ seq (stale-buffer witness, see do_read).
 *
 * Build: ./build.sh (clang thumbv8m.main, same flags as fwpatch/build.sh, linked by
 * fwpatch/tools/minilink.py). No libc, no bss, no data.
 */
#include "romstub.h"

typedef unsigned int u32;
typedef unsigned char u8;
typedef u32 (*card_read_fn)(u32 lba, u32 count, u8 *buf);

#define REG32(a) (*(volatile u32 *)(a))
#define REG8(a)  (*(volatile u8 *)(a))

static inline __attribute__((always_inline)) u32 irq_save(void)
{
    u32 primask;
    __asm volatile("mrs %0, primask\n\tcpsid i" : "=r"(primask) : : "memory");
    return primask;
}

static inline __attribute__((always_inline)) void irq_restore(u32 primask)
{
    __asm volatile("msr primask, %0" : : "r"(primask) : "memory");
}

static inline __attribute__((always_inline)) void barrier(void)
{
    __asm volatile("dsb\n\tdmb" : : : "memory");
}

static inline __attribute__((always_inline)) void wd_feed(void)
{
    REG32(WD_CTL) = WD_CTL_FEED;
}

/* zlib CRC-32 (reflected, poly 0xEDB88320), nibble table: 64 bytes of rodata. */
static const u32 crc_nib[16] = {
    0x00000000u, 0x1db71064u, 0x3b6e20c8u, 0x26d930acu, 0x76dc4190u, 0x6b6b51f4u,
    0x4db26158u, 0x5005713cu, 0xedb88320u, 0xf00f9344u, 0xd6d6a3e8u, 0xcb61b38cu,
    0x9b64c2b0u, 0x86d3d2d4u, 0xa00ae278u, 0xbdbdf21cu,
};

static u32 crc32_buf(const volatile u8 *p, u32 n)
{
    u32 c = 0xffffffffu;
    for (u32 i = 0; i < n; i++) {
        if ((i & 0x1fffu) == 0)
            wd_feed();
        c ^= p[i];
        c = (c >> 4) ^ crc_nib[c & 15u];
        c = (c >> 4) ^ crc_nib[c & 15u];
    }
    return ~c;
}

static u32 do_read(volatile struct rs_params *p, u32 api)
{
    u32 lba = p->lba, count = p->count, chunk = p->chunk;
    card_read_fn card_read = (card_read_fn)api;

    if (count == 0 || count > RS_MAX_SECTORS || lba + count < lba)
        return RS_ST_BAD_ARGS;
    if (chunk == 0)
        chunk = (count < RS_DEFAULT_CHUNK) ? count : RS_DEFAULT_CHUNK;
    if (chunk > count)
        return RS_ST_BAD_ARGS;
    if ((api & 1u) == 0 || (api & ~1u) >= BROM_ROM_END || (api & ~1u) == 0)
        return RS_ST_BAD_API;

    /*
     * Poison the part of the buffer this READ will use with a per-run pattern (seq differs between
     * the host's two reads of a block). A sector that card_read reports OK but does not actually
     * write keeps the pattern: the host rejects it, and the double read can never agree on stale
     * bytes left over from the previous run.
     */
    volatile u32 *w = (volatile u32 *)RS_BUF;
    u32 pat = RS_POISON ^ p->seq;
    for (u32 i = 0; i < count * (RS_SECTOR / 4u); i++) {
        if ((i & 0x7ffu) == 0)
            wd_feed();
        w[i] = pat;
    }

    u32 done = 0;
    while (done < count) {
        u32 n = count - done;
        if (n > chunk)
            n = chunk;
        wd_feed();
        u32 r = card_read(lba + done, n, (u8 *)(RS_BUF + done * RS_SECTOR));
        p->calls = p->calls + 1u;
        if (r != 0) {
            p->fail_lba = lba + done;
            p->card_ret = r;
            p->done_sectors = done;
            p->crc32 = crc32_buf((const volatile u8 *)RS_BUF, done * RS_SECTOR);
            return RS_ST_CARD_ERR;
        }
        done += n;
    }
    wd_feed();
    p->done_sectors = done;
    p->crc32 = crc32_buf((const volatile u8 *)RS_BUF, done * RS_SECTOR);
    return RS_ST_OK;
}

/*
 * Entry. Called by the ROM as p_launch(5, entry, 0): r0 = 5 (BOOT_TYPE_USB), r1 = entry, r2 = 0.
 * Plain AAPCS function: r4-r11 and SP are preserved (the ROM loop keeps its start time in r4,
 * 0x2ff60aa8 in r5 and 0x2ff60000 in r6 across the call).
 */
__attribute__((section(".text.entry"), used, noinline))
void romstub_entry(u32 boot_type, u32 entry, u32 phy)
{
    (void)boot_type; (void)entry; (void)phy;
    volatile struct rs_params *p = (volatile struct rs_params *)RS_PARAM;
    u32 lr = (u32)__builtin_return_address(0);
    u32 primask = irq_save();      /* no USB IRQ (and no DMA sharing) until the block is final */
    u32 st;

    p->status = RS_ST_RUNNING;
    p->version = RS_VERSION;
    p->entry_lr = lr;
    p->api_ptr = REG32(BROM_API_CARD_READ);
    p->run_flag_seen = REG8(BROM_RUN_FLAG);
    p->flags = (lr == BROM_LOOP_RET) ? RS_F_ROM_MATCH : 0u;
    p->calls = 0;
    p->fail_lba = 0;
    p->card_ret = 0;
    p->crc32 = 0;
    p->done_sectors = 0;

    if (p->magic != RS_MAGIC) {
        st = RS_ST_BAD_MAGIC;
    } else if (p->op == RS_OP_PING) {
        st = RS_ST_OK;
    } else if (p->op == RS_OP_READ) {
        st = do_read(p, p->api_ptr);
    } else if (p->op == RS_OP_RESET) {
        p->status = RS_ST_OK;
        p->done_seq = p->seq;
        barrier();
        REG32(WD_CTL) = WD_CTL_RESET;  /* same value as BROM 0x3290 / app sys_pm_reboot */
        for (;;)
            ;
    } else {
        st = RS_ST_BAD_OP;
    }

    p->status = st;
    /*
     * The ROM loop relaunches the entry while [0x2ff60ab1] == 0xff (BROM 0x19d6-0x19da). Clear it
     * only when the call came from the public-ROM loop shape (LR 0x19f3) and the byte is still
     * 0xff; on an unknown ROM leave its RAM alone (a relaunch only repeats an idempotent read).
     */
    if (lr == BROM_LOOP_RET && REG8(BROM_RUN_FLAG) == 0xffu) {
        REG8(BROM_RUN_FLAG) = 0;
        p->flags = p->flags | RS_F_FLAG_CLEAR;
    }
    barrier();
    p->done_seq = p->seq;          /* written last: the host polls this field */
    barrier();
    irq_restore(primask);
}
