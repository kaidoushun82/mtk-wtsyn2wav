#!/usr/bin/env python3
"""
render_midi.py - render a MIDI file to a mono WAV using the ARM melody parser
(melody_par.a) and wavetable synthesizer (melody_syn.a), emulated with Unicorn.

    python3 render_midi.py song.mid wavetable.bin out.wav [options]

Pipeline (per `period` ms block):
    MelPar_Parse(hdl, period, &delta, evtbuf, &evtlen)   -> MIDI events
    MelSyn_Synthesis(hdl, evtbuf, pcmbuf, 0)             -> 16-bit stereo PCM
    downmix (L+R)/2 -> mono -> WAV
"""
import argparse
import struct
import sys
import time
import wave

from elf_emulator import ELFEmulator

# MELSYN_SR
SR_ENUM = {8000: 0, 12000: 1, 16000: 2, 24000: 3, 32000: 4, 48000: 5}
# MELSYN_STATUS / MELPAR_STATUS
MELSYN_SUCCESS, MELSYN_END, MELSYN_NOACTIVE_TONE = 0, 2, 6
MELPAR_SUCCESS, MELPAR_EOF, MELPAR_TIMEUP = 0, 2, 6
PARSE_NAMES = {0: "SUCCESS", 1: "BADFORMAT", 2: "EOF", 3: "OPRATION_FAIL",
               4: "PARAMETER_FAIL", 5: "NONSEEKABLE", 6: "TIMEUP", 7: "GETCH_FAIL"}


def check_wavetable(wt):
    """Cheap sanity check of what LoadWavetable() will walk (see README notes)."""
    if len(wt) < 2304 + 16:
        print("[warn] wavetable is only %d bytes; header alone needs >= 2320" % len(wt))
        return
    n_melodic, n_perc = struct.unpack_from("<HH", wt, 2304)[0], struct.unpack_from("<HH", wt, 2308)[0]
    if n_melodic > 128 or n_perc > 128:
        print("[warn] wavetable header at +0x900 looks wrong (melodic=%d, percussion=%d); "
              "wrong file or wrong format?" % (n_melodic, n_perc))
    else:
        print("[wavetable] %d bytes, %d melodic + %d percussion entries" % (len(wt), n_melodic, n_perc))


def render(args):
    emu = ELFEmulator(args.elf)

    if args.fast_forward:
        n = emu.fast_forward_thumb_spin_loops("MelPar_Parse")
        print("[emu] fast-forwarding %d busy-wait loops in MelPar_Parse" % n)

    midi = open(args.midi, "rb").read()
    wavetable = open(args.wavetable, "rb").read()
    check_wavetable(wavetable)

    rate, period = args.rate, args.period
    if rate not in SR_ENUM:
        sys.exit("unsupported sample rate %d (choose from %s)" % (rate, sorted(SR_ENUM)))

    scratch = emu.alloc(64)

    # ---- parser ---------------------------------------------------------
    emu.call("MelPar_GetBufferSize", scratch, scratch + 4)
    par_inter, evt_size = emu.read_u32(scratch), emu.read_u32(scratch + 4)
    par_buf, evt_buf = emu.alloc(par_inter), emu.alloc(evt_size)
    midi_ptr = emu.alloc_bytes(midi)

    # MelPar_Init(InterBuf, InputBuf, filelen, mode=BUFFER_MODE, inst, maxpoly,
    #             data_hdl, getdata, channel_hdl, getchannel)
    par = emu.call("MelPar_Init", par_buf, midi_ptr, len(midi), 0, 0,
                   args.polyphony, 0, 0, 0, 0)
    if par == 0:
        sys.exit("MelPar_Init failed: not a valid MIDI/IMY/JTS/CMI file?")
    fmt = emu.call("MelPar_QueryFormat", par)
    duration_ms = emu.call("MelPar_GetDuration", par)
    print("[parser] format=%s duration=%.2fs spmidi=%d" % (
        ["SMF", "IMY", "JTS", "CMI", "DEV"][fmt] if fmt < 5 else fmt,
        duration_ms / 1000.0, emu.call("MelPar_isSpMidi", par)))

    # ---- synthesizer ----------------------------------------------------
    r = emu.call("MelSyn_GetBufferSize", scratch, scratch + 4, SR_ENUM[rate], period)
    if r != 0:
        sys.exit("MelSyn_GetBufferSize failed (%d)" % r)
    syn_inter, pcm_size = emu.read_u32(scratch), emu.read_u32(scratch + 4)
    syn_buf, pcm_buf = emu.alloc(syn_inter), emu.alloc(pcm_size)
    wt_ptr = emu.alloc_bytes(wavetable)
    samples_per_block = pcm_size // 4                 # 16-bit stereo

    # MelSyn_Init(InterBuf, sr, maxpoly, finesynbound, period, tonegain, wavtab,
    #             evt_hdl, evtcallback, tone_hdl, gettone)
    syn = emu.call("MelSyn_Init", syn_buf, SR_ENUM[rate], args.polyphony, args.fine,
                   period, args.tonegain & 0xFFFFFFFF, wt_ptr,
                   0, emu.get_function("host_evt_callback"),
                   0, emu.get_function("host_gettone"))
    if syn == 0:
        sys.exit("MelSyn_Init failed (bad parameters)")
    print("[synth] %d Hz, period %d ms -> %d samples/block, polyphony %d" % (
        rate, period, samples_per_block, args.polyphony))

    if args.volume is not None:
        emu.call("MelSyn_SetLevel", syn, args.volume)

    # ---- render loop ----------------------------------------------------
    mono = bytearray()
    empty_evt = emu.alloc_bytes(b"\x00\x00")           # [u16 len=0] -> "no events"
    parse_done = False
    tail_blocks = 0
    max_tail = max(1, args.tail_ms // period)
    max_blocks = int(args.max_seconds * 1000 // period)
    silent_run = 0
    t0 = time.time()
    peak = 0

    for block in range(max_blocks):
        if not parse_done:
            st = emu.call("MelPar_Parse", par, period, scratch + 8, evt_buf, scratch + 12)
            evts = evt_buf
            if st != MELPAR_SUCCESS:
                parse_done = True
                if st not in (MELPAR_EOF, MELPAR_TIMEUP):
                    print("[parser] stopped with status %s at block %d" %
                          (PARSE_NAMES.get(st, st), block))
        else:
            evts = empty_evt
            tail_blocks += 1

        syn_st = emu.call("MelSyn_Synthesis", syn, evts, pcm_buf, 0)
        pcm = emu.read(pcm_buf, pcm_size)
        samples = struct.unpack("<%dh" % (len(pcm) // 2), pcm)
        left, right = samples[0::2], samples[1::2]
        blk = [(l + r_) >> 1 for l, r_ in zip(left, right)]       # stereo -> mono
        if args.keep_left:
            blk = list(left)
        peak = max(peak, max((abs(s) for s in blk), default=0))
        mono += struct.pack("<%dh" % len(blk), *blk)

        if parse_done:
            quiet = all(abs(s) < args.silence_thresh for s in blk)
            silent_run = silent_run + 1 if quiet else 0
            if syn_st == MELSYN_NOACTIVE_TONE or silent_run >= args.silence_blocks \
                    or tail_blocks >= max_tail:
                break

        if block % 250 == 0 and block:
            print("\r[render] %5.1fs rendered (%.1fs wall)" % (
                block * period / 1000.0, time.time() - t0), end="", flush=True)

    print("\r[render] done: %.2fs of audio in %.1fs wall, peak=%d/32767%s" % (
        len(mono) / 2 / rate, time.time() - t0, peak,
        "  (SILENT - check the wavetable)" if peak == 0 else ""))

    with wave.open(args.out, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(bytes(mono))
    print("[out] wrote", args.out)
    return peak


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("midi")
    ap.add_argument("wavetable", help="wavetable binary passed to MelSyn_Init()")
    ap.add_argument("out", help="output .wav (mono, 16-bit)")
    ap.add_argument("--elf", default="build/melody.elf")
    ap.add_argument("--rate", type=int, default=32000)
    ap.add_argument("--period", type=int, default=20, help="ms per synthesis block")
    ap.add_argument("--polyphony", type=int, default=32)
    ap.add_argument("--fine", type=int, default=16, help="finesynbound")
    ap.add_argument("--tonegain", type=int, default=512,
                    help="per-tone gain passed to MelSyn_Init (0 = silence; ~1024+ hits the limiter)")
    ap.add_argument("--volume", type=int, default=None, help="MelSyn_SetLevel 0..100")
    ap.add_argument("--tail-ms", type=int, default=3000, help="max release tail after the last event")
    ap.add_argument("--silence-blocks", type=int, default=25)
    ap.add_argument("--silence-thresh", type=int, default=4)
    ap.add_argument("--max-seconds", type=float, default=900)
    ap.add_argument("--keep-left", action="store_true", help="use left channel instead of (L+R)/2")
    ap.add_argument("--fast-forward", action="store_true",
                    help="skip the empty busy-wait loops in MelPar_Parse (only needed if the "
                         "hook functions in glue.c are placeholders that fail the check)")
    render(ap.parse_args())


if __name__ == "__main__":
    main()
