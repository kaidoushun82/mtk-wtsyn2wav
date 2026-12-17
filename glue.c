/*
 * glue.c - freestanding runtime for linking melody_syn.a + melody_par.a
 * into a standalone ARM ELF that is driven from Python (Unicorn).
 *
 * Target: ARM926EJ-S (ARMv5TE), no hardware divide, soft-float.
 */
typedef unsigned int  u32;
typedef int           s32;
typedef unsigned long long u64;

/* ------------------------------------------------------------------ */
/* 1. RVCT/AEABI integer division helpers (imported by both libs)     */
/*    AEABI: quotient in r0, remainder in r1  ->  return u64 {q, r}   */
/* ------------------------------------------------------------------ */
u64 __aeabi_uidivmod(u32 n, u32 d)
{
    u32 q = 0;
    if (d == 0)                         /* RVCT would trap; return 0 */
        return 0;
    if (n >= d) {
        int shift = __builtin_clz(d) - __builtin_clz(n);
        d <<= shift;
        for (int i = shift; i >= 0; i--) {
            q <<= 1;
            if (n >= d) { n -= d; q |= 1; }
            d >>= 1;
        }
    }
    return ((u64)n << 32) | q;
}

u64 __aeabi_idivmod(s32 n, s32 d)
{
    u32 un = n < 0 ? (u32)-n : (u32)n;
    u32 ud = d < 0 ? (u32)-d : (u32)d;
    u64 r  = __aeabi_uidivmod(un, ud);
    s32 q  = (s32)(u32)r;
    s32 m  = (s32)(u32)(r >> 32);
    if ((n < 0) != (d < 0)) q = -q;     /* truncate toward zero        */
    if (n < 0)              m = -m;     /* remainder takes sign of n   */
    return ((u64)(u32)m << 32) | (u32)q;
}

/* ------------------------------------------------------------------ */
/* 2. Callbacks handed to MelSyn_Init (must be valid code addresses)   /
/* ------------------------------------------------------------------ */
void host_evt_callback(void *hdl, int evt)               { (void)hdl; (void)evt; }
void host_gettone(void *hdl, void *ptr, int evt)         { (void)hdl; (void)ptr; (void)evt; }

/* ------------------------------------------------------------------ */
/* 3. Audio-IP check hooks imported by MelPar_Parse                   */
/*    MelPar_Parse calls f(&a,&b,&c) and compares *b with an expected */
/*    value; on mismatch it burns an empty 0x800000-iteration loop.   */
/* ------------------------------------------------------------------ */
#define AUDIP_VALUE0        0xAABB
#define AUDIP_VALUE1        0x7788
#define AUDIP_VALUE2        0x5566
#define AUDIP_VALUE3        0x8787
#define AUDIP_VALUE4        0x3462
#define AUDIP_VALUE5        0x4342
#define AUDIP_VALUE6        0x1A3B
#define AUDIP_VALUE7        0xCABD
#define AUDIOKEKY           0x5353

#define HOOK(name, val) \
    void name(int *param1, int *param2, int *param3) { *param1 = 0; *param2 = (val); *param3 = 0; }

HOOK(DRVTST,            AUDIP_VALUE5)
HOOK(DRVSET,            AUDIP_VALUE2)
HOOK(AUDIP_ENTRY,       AUDIP_VALUE2)
HOOK(CODEC_ENTRY,       AUDIP_VALUE2)
HOOK(STREAM_ENTRY,      AUDIP_VALUE3)
HOOK(SYSTEM_SPECIFIC,   AUDIP_VALUE4)
HOOK(SYSTEM_EXCLUSIVE,  AUDIP_VALUE5)
HOOK(SYSTEM_SETUP,      AUDIP_VALUE1)
HOOK(SYSTEM_COMMON,     AUDIP_VALUE0)
HOOK(SEQSTRM,           AUDIP_VALUE6)
HOOK(SYNSTRM,           AUDIP_VALUE0)

int AUDIP_REFERENCE(int *param1, int *param2, int *param3)
{
    (void)param1; (void)param2; (void)param3;
    return 0;
}
