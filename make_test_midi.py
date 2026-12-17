#!/usr/bin/env python3
"""Write a small Standard MIDI File for testing: C-major scale, then a chord,
plus a few drum hits on channel 10.   usage: make_test_midi.py out.mid [program]"""
import struct
import sys


def vlq(n):
    out = [n & 0x7F]
    n >>= 7
    while n:
        out.append((n & 0x7F) | 0x80)
        n >>= 7
    return bytes(reversed(out))


def build(program=0, tpqn=480):
    ev = []                                   # (abs_tick, order, bytes)
    ev.append((0, 0, b"\xFF\x51\x03" + (500000).to_bytes(3, "big")))   # 120 bpm
    ev.append((0, 1, bytes([0xC0, program])))                          # program change
    ev.append((0, 2, bytes([0xB0, 7, 100])))                           # channel volume
    t = 0
    for note in (60, 62, 64, 65, 67, 69, 71, 72):                      # scale
        ev.append((t, 3, bytes([0x90, note, 96])))
        ev.append((t + tpqn - 40, 2, bytes([0x80, note, 0])))
        t += tpqn
    for note in (60, 64, 67, 72):                                      # chord, 2 beats
        ev.append((t, 3, bytes([0x90, note, 90])))
        ev.append((t + 2 * tpqn, 2, bytes([0x80, note, 0])))
    t += 2 * tpqn
    for i, drum in enumerate((36, 38, 42, 38)):                        # drums
        ev.append((t + i * tpqn // 2, 3, bytes([0x99, drum, 110])))
        ev.append((t + i * tpqn // 2 + 100, 2, bytes([0x89, drum, 0])))
    end = t + 2 * tpqn
    ev.append((end, 9, b"\xFF\x2F\x00"))

    ev.sort(key=lambda e: (e[0], e[1]))
    trk, last = b"", 0
    for tick, _, data in ev:
        trk += vlq(tick - last) + data
        last = tick
    return (b"MThd" + struct.pack(">IHHH", 6, 0, 1, tpqn) +
            b"MTrk" + struct.pack(">I", len(trk)) + trk)


if __name__ == "__main__":
    out = sys.argv[1] if len(sys.argv) > 1 else "test.mid"
    prog = int(sys.argv[2]) if len(sys.argv) > 2 else 0
    open(out, "wb").write(build(prog))
    print("wrote", out)
