/*
 * romstub.h - memory layout and parameter block of the ROM-only eMMC read stub.
 *
 * Target: Actions ATS3085S ("leopard") boot ROM ADFU, as in the public leopard brom.hex.
 * The stub is uploaded with the ROM's own RAM-write command (CBW 0xCD/0x13), started with the
 * ROM's run command (0xCD/0x20) and read back with the ROM's RAM-read command (0xCD/0x93).
 * It only READS the boot storage, through the ROM API slot p_brom_card_read ([0x188 + 0xc]).
 *
 * Every number below is mirrored in layout.py; tests/test_romstub.py checks that both agree.
 * Evidence for each BROM address is in research_private/.../static2/rom_stub.md.
 */
#ifndef ROMSTUB_H
#define ROMSTUB_H

/* ---- placement in SRAM (all inside the window the vendor loader adfus_u.bin occupies,
 *      0x2ff70000..0x2ff7df64, and above DT's mbrec image 0x2ff70000..0x2ff71600) ---- */
#define RS_CODE_BASE    0x2ff72000u   /* stub code; run entry = RS_CODE_BASE | 1          */
#define RS_CODE_MAX     0x00000800u   /* code must fit below the parameter block          */
#define RS_PARAM        0x2ff72800u   /* parameter / result block (struct rs_params)      */
#define RS_BUF          0x2ff73000u   /* sector buffer                                    */
#define RS_BUF_SIZE     0x0000a000u   /* 40 KiB -> 80 sectors, ends at 0x2ff7d000          */
#define RS_SECTOR       512u
#define RS_MAX_SECTORS  (RS_BUF_SIZE / RS_SECTOR)
#define RS_DEFAULT_CHUNK 16u          /* sectors per p_brom_card_read call (CMD18 + CMD12) */

/* ---- boot ROM facts (public leopard brom.hex) ---- */
#define BROM_API_CARD_READ  0x00000194u /* brom_api_t at 0x188, slot +0xc = p_brom_card_read */
#define BROM_ROM_END        0x00008000u /* a valid API pointer is odd and below this         */
#define BROM_RUN_FLAG       0x2ff60ab1u /* ROM loop relaunches the run entry while == 0xff   */
#define BROM_LOOP_RET       0x000019f3u /* LR seen by the stub: bl 0x220 at 0x19ee, Thumb    */
#define WD_CTL              0x4000c020u
#define WD_CTL_FEED         0x1du       /* exactly what the ROM loop writes (0x3280)         */
#define WD_CTL_RESET        0x5fu       /* what ROM 0x3290 and the app's sys_pm_reboot write */

/* ---- parameter block ---- */
#define RS_MAGIC        0x42545352u   /* "RSTB" little endian */
#define RS_VERSION      0x00010001u   /* 1.1: READ poisons the buffer first (RS_POISON ^ seq) */
#define RS_POISON       0x5afe0000u   /* READ fills RS_BUF[0..count*512) with this ^ seq first, so a
                                         sector card_read did not write shows up on the host */

#define RS_OP_PING      3u            /* touch nothing, report entry LR / API pointer        */
#define RS_OP_READ      1u            /* read `count` sectors from `lba` into RS_BUF          */
#define RS_OP_RESET     2u            /* watchdog reset (leave ADFU); never returns           */

#define RS_ST_OK        0u
#define RS_ST_BAD_MAGIC 1u
#define RS_ST_BAD_ARGS  2u
#define RS_ST_CARD_ERR  3u            /* p_brom_card_read returned non-zero                  */
#define RS_ST_BAD_API   4u            /* API slot does not hold an odd ROM address           */
#define RS_ST_BAD_OP    5u
#define RS_ST_RUNNING   0xffffffffu

/* flags (out) */
#define RS_F_ROM_MATCH  1u            /* entry LR == BROM_LOOP_RET: public-ROM loop shape    */
#define RS_F_FLAG_CLEAR 2u            /* stub cleared BROM_RUN_FLAG before returning         */

#ifndef __ASSEMBLER__
struct rs_params {                    /* offsets are part of the host protocol              */
    unsigned int magic;               /* 0x00 in  RS_MAGIC                                  */
    unsigned int op;                  /* 0x04 in  RS_OP_*                                   */
    unsigned int lba;                 /* 0x08 in  first sector (512-byte units)             */
    unsigned int count;               /* 0x0c in  sectors, 1..RS_MAX_SECTORS                */
    unsigned int chunk;               /* 0x10 in  sectors per card_read call, 0 = default   */
    unsigned int seq;                 /* 0x14 in  host sequence number                      */
    unsigned int status;              /* 0x18 out RS_ST_*                                   */
    unsigned int done_seq;            /* 0x1c out copy of seq, written last                 */
    unsigned int fail_lba;            /* 0x20 out first LBA of the failing call             */
    unsigned int card_ret;            /* 0x24 out raw return value of the failing call      */
    unsigned int crc32;               /* 0x28 out zlib CRC-32 of the sectors read           */
    unsigned int calls;               /* 0x2c out number of card_read calls made            */
    unsigned int version;             /* 0x30 out RS_VERSION                                */
    unsigned int api_ptr;             /* 0x34 out value of the API slot (public ROM 0x1a91) */
    unsigned int entry_lr;            /* 0x38 out LR at entry (public ROM 0x19f3)           */
    unsigned int flags;               /* 0x3c out RS_F_*                                    */
    unsigned int run_flag_seen;       /* 0x40 out byte at BROM_RUN_FLAG on entry (0xff)     */
    unsigned int done_sectors;        /* 0x44 out sectors actually read                     */
};
#define RS_PARAM_SIZE   0x48u
#endif

#endif /* ROMSTUB_H */
