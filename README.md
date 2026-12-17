# MTK WTSyn to WAV - MIDI -> 32 kHz mono WAV using MediaTek Wavetable Synthesizer libraries under Unicorn

## DISCLAIMER! The tool was made in whole with assistance of an AI tool (Anthropic Claude). The Synthesizer libraries (melody_par.a and melody_syn.a) can be found in any MAUI sourcetree, thus not provided.

```
./build.sh <dir with melody_syn.a + melody_par.a>     # -> build/melody.elf
python3 make_test_midi.py test.mid                     # optional test file
python3 render_midi.py song.mid wavetable.bin out.wav  # -> 32000 Hz, mono, 16-bit
# e.g. python3 render_midi.py test.mid wavetable_wt20k_slim demo_test.wav
```
Requires (to be installed with pip install): `unicorn`, `pyelftools`, `clang`, `ld.lld`, `ar` (only for build.sh).

## Files
| file | purpose |
|---|---|
| `build.sh` | extracts the `.a` files, compiles `glue.c`, links everything into one ARM ELF (Thumb/ARM interworking handled by lld) |
| `glue.c` | `__aeabi_idivmod/uidivmod` (needed by both libs), empty synth callbacks... |
| `elf_emulator.py` | ELF emulator under Unicorn: `call(name,*args)` with a real return trap, heap allocator |
| `render_midi.py` | driver: parse -> synthesize -> stereo-to-mono -> WAV |
| `make_test_midi.py` | writes a small SMF (scale, chord, drums) for functionality tests |

## What is verified (with MediaTek's WT20K (slim) wavetable, present on many cheap keypad phones with a MT6261(A/D(A)/M(A)) chipset)
* Both archives link into one ELF; the 12 audio-IP hook functions in `glue.c` are MediaTek implementations from [audio_exp.h](https://github.com/Ever-Never/Embedded-GUI-for-MT2523/blob/master/middleware/MTK/audio/mp3_codec/inc/audip_exp.h),
  so `MelPar_Parse`'s checks pass natively.
* Parser: test file recognised as SMF, duration 5.85 s, tempo/volume/note events present.
* All 16 note-ons reach `MN_On`; all find regions in the wavetable and start tones.
* Output is 16-bit interleaved stereo (4 bytes/sample), near-centre-panned; mixed to mono with (L+R)/2.
* Pitch: all 8 scale notes land on the correct note, at 16/24/32/48 kHz alike.
* Rendering speed: ~6 s of music in ~0.2 s wall time.

## Known quirks
* `--tonegain` (MelSyn_Init "tonegain") is a linear gain: 0 is silence, 512 (default) peaks around 16k for a
  chord, ~1024+ reaches the built-in limiter (~28.8k). Raise/lower to taste.
* Every note measures a constant ~-22 cents flat, independent of sample rate, so it is most likely in
  the wavetable's tuning data / synth tables rather than the emulation. Worth a check against the real device.

## Optional: --fast-forward
Only for the case where the hook functions are placeholders that fail MelPar_Parse's check (each failing
call spins ~1.5 s). With the real hooks it is not needed and is off by default.
