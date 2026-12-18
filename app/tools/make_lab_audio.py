#!/usr/bin/env python3
"""Makes the playback-format lab clips (logic/life.js LAB, private_notes).

Plain synthetic sound only: a click at the very start (so a gap or a late start can be seen and heard), then
a tone that slides up a little. Written to src/assets/lab/:
  tone_<fmt>.<ext>  1.0 s each, the same sound in every format:
     w8k16.wav   8 kHz 16-bit PCM WAV          w8k8.wav   8 kHz 8-bit unsigned PCM WAV
     w8kmu.wav   8 kHz mu-law WAV (tag 7)       w16k16.wav 16 kHz 16-bit PCM WAV
     w24k16.wav  24 kHz 16-bit PCM WAV          w8kima.wav 8 kHz IMA ADPCM WAV (written here; afconvert cannot encode it)
     aac.m4a     AAC in MPEG-4 (afconvert)       aac.aac    AAC ADTS (afconvert)
     mp3.mp3     MPEG-2 Layer III 24 kHz 128 kbps mono, like Muse's voice (lame, if it is on the Mac)
  seq_0.wav ... seq_9.wav     1.0 s each, 8 kHz 16-bit PCM: piece k is a click and a tone of 400 + 40 k Hz
  mseq_0.mp3 ... mseq_9.mp3   the same pieces as MP3 (24 kHz, 32 kbps; lame), if lame is there
(Raw .pcm pieces were tried too: `gx build` leaves .pcm files out of the package, so they are not made.)
Only macOS built-in tools (afconvert) and an already installed lame are used; nothing is downloaded.
usage: python3 tools/make_lab_audio.py [muse-app dir]
"""
import math, os, shutil, struct, subprocess, sys, tempfile, wave

ROOT = sys.argv[1] if len(sys.argv) > 1 else os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
OUT = os.path.join(ROOT, "src/assets/lab")
LAME = shutil.which("lame") or ("/opt/homebrew/bin/lame" if os.path.exists("/opt/homebrew/bin/lame") else None)


def sound(rate, ms=1000, f0=500.0, f1=700.0, amp=0.45):
    """16-bit samples: 4 ms click (full-scale square), 6 ms silence, then a tone sliding f0 -> f1 with 10 ms fades"""
    n = rate * ms // 1000
    out, ph = [], 0.0
    click = rate * 4 // 1000
    gap = rate * 10 // 1000
    fade = rate * 10 // 1000
    for i in range(n):
        if i < click:
            v = 0.9 if (i // max(1, rate // 2000)) % 2 == 0 else -0.9
        elif i < gap:
            v = 0.0
        else:
            t = (i - gap) / max(1, n - gap)
            f = f0 + (f1 - f0) * t
            ph += 2 * math.pi * f / rate
            g = min(1.0, (i - gap) / fade, (n - 1 - i) / fade)
            v = amp * g * math.sin(ph)
        out.append(max(-32767, min(32767, int(round(v * 32767)))))
    return out


def write_pcm16(path, rate, s):
    with wave.open(path, "wb") as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(rate)
        w.writeframes(struct.pack("<%dh" % len(s), *s))


def write_pcm8(path, rate, s):
    with wave.open(path, "wb") as w:
        w.setnchannels(1); w.setsampwidth(1); w.setframerate(rate)
        w.writeframes(bytes(((v >> 8) + 128) & 0xff for v in s))


def ulaw(v):
    sign = 0
    if v < 0: sign, v = 0x80, -v
    v = min(v, 32635) + 0x84
    exp, m = 7, 0x4000
    while (v & m) == 0 and exp > 0: exp -= 1; m >>= 1
    return ~(sign | (exp << 4) | ((v >> (exp + 3)) & 0x0f)) & 0xff


def write_ulaw(path, rate, s):
    data = bytes(ulaw(v) for v in s)
    # WAVE_FORMAT_MULAW (7): fmt chunk of 18 bytes (cbSize 0) and a fact chunk, as the spec asks for non-PCM
    fmt = struct.pack("<HHIIHHH", 7, 1, rate, rate, 1, 8, 0)
    fact = struct.pack("<I", len(s))
    body = b"WAVE" + b"fmt " + struct.pack("<I", len(fmt)) + fmt + b"fact" + struct.pack("<I", 4) + fact + b"data" + struct.pack("<I", len(data)) + data
    if len(data) & 1: body += b"\0"
    with open(path, "wb") as f:
        f.write(b"RIFF" + struct.pack("<I", len(body)) + body)


IMA_STEP = [7, 8, 9, 10, 11, 12, 13, 14, 16, 17, 19, 21, 23, 25, 28, 31, 34, 37, 41, 45, 50, 55, 60, 66, 73, 80, 88, 97, 107, 118,
            130, 143, 157, 173, 190, 209, 230, 253, 279, 307, 337, 371, 408, 449, 494, 544, 598, 658, 724, 796, 876, 963, 1060, 1166,
            1282, 1411, 1552, 1707, 1878, 2066, 2272, 2499, 2749, 3024, 3327, 3660, 4026, 4428, 4871, 5358, 5894, 6484, 7132, 7845,
            8630, 9493, 10442, 11487, 12635, 13899, 15289, 16818, 18500, 20350, 22385, 24623, 27086, 29794, 32767]
IMA_IDX = [-1, -1, -1, -1, 2, 4, 6, 8]


def write_ima(path, rate, s, block=256):
    """IMA (DVI) ADPCM WAV, format tag 0x11, mono, 4 bits a sample (afconvert can read it but not write it).
    Each block: a 4-byte header (first sample, step index), then (block-4)*2 samples, low nibble first."""
    spb = (block - 4) * 2 + 1
    out = bytearray()
    idx = 0
    for b0 in range(0, len(s), spb):
        chunk = s[b0:b0 + spb]
        chunk = chunk + [chunk[-1]] * (spb - len(chunk))
        pred = chunk[0]
        out += struct.pack("<hBB", pred, idx, 0)
        nib = []
        for v in chunk[1:]:
            step = IMA_STEP[idx]
            d = v - pred
            code = 0
            if d < 0: code = 8; d = -d
            diff = step >> 3
            if d >= step: code |= 4; d -= step; diff += step
            if d >= step >> 1: code |= 2; d -= step >> 1; diff += step >> 1
            if d >= step >> 2: code |= 1; diff += step >> 2
            pred = max(-32768, min(32767, pred - diff if code & 8 else pred + diff))
            idx = max(0, min(88, idx + IMA_IDX[code & 7]))
            nib.append(code)
        for i in range(0, len(nib), 2):
            out.append(nib[i] | (nib[i + 1] << 4))
    nblocks = len(out) // block
    fmt = struct.pack("<HHIIHHHH", 0x11, 1, rate, rate * block // spb, block, 4, 2, spb)
    body = b"WAVE" + b"fmt " + struct.pack("<I", len(fmt)) + fmt + b"fact" + struct.pack("<I", 4) + struct.pack("<I", len(s)) + \
        b"data" + struct.pack("<I", len(out)) + bytes(out)
    with open(path, "wb") as f:
        f.write(b"RIFF" + struct.pack("<I", len(body)) + body)
    return nblocks


def afconvert(src, dst, *args):
    r = subprocess.run(["afconvert", *args, src, dst], capture_output=True, text=True)
    if r.returncode != 0 or not os.path.exists(dst):
        print("  afconvert failed for", os.path.basename(dst), (r.stderr or r.stdout).strip()[:200])
        return False
    return True


def lame(src, dst, *args):
    if not LAME:
        print("  no lame on this Mac: skipped", os.path.basename(dst)); return False
    r = subprocess.run([LAME, "--quiet", "--noreplaygain", *args, src, dst], capture_output=True, text=True)
    if r.returncode != 0:
        print("  lame failed for", os.path.basename(dst), r.stderr.strip()[:200]); return False
    return True


def main():
    os.makedirs(OUT, exist_ok=True)
    for f in os.listdir(OUT):
        if f.startswith(("tone_", "seq_", "mseq_", "pseq_")): os.remove(os.path.join(OUT, f))
    tmp = tempfile.mkdtemp()
    try:
        P = lambda n: os.path.join(OUT, n)
        s8, s16, s24 = sound(8000), sound(16000), sound(24000)
        write_pcm16(P("tone_w8k16.wav"), 8000, s8)
        write_pcm8(P("tone_w8k8.wav"), 8000, s8)
        write_ulaw(P("tone_w8kmu.wav"), 8000, s8)
        write_pcm16(P("tone_w16k16.wav"), 16000, s16)
        write_pcm16(P("tone_w24k16.wav"), 24000, s24)
        write_ima(P("tone_w8kima.wav"), 8000, s8)
        src24 = os.path.join(tmp, "t24.wav"); write_pcm16(src24, 24000, s24)
        afconvert(src24, P("tone_aac.m4a"), "-f", "m4af", "-d", "aac", "-b", "32000")
        afconvert(src24, P("tone_aac.aac"), "-f", "adts", "-d", "aac", "-b", "32000")
        # like Muse's own voice: MPEG-2 Layer III, 24 kHz, 128 kbps CBR, mono; no Xing/Info frame (-t)
        lame(src24, P("tone_mp3.mp3"), "-t", "-m", "m", "-b", "128", "--resample", "24")
        for k in range(10):
            s = sound(8000, 1000, 400 + 40 * k, 400 + 40 * k, 0.4)
            write_pcm16(P("seq_%d.wav" % k), 8000, s)
            t = os.path.join(tmp, "s%d.wav" % k); write_pcm16(t, 24000, sound(24000, 1000, 400 + 40 * k, 400 + 40 * k, 0.4))
            lame(t, P("mseq_%d.mp3" % k), "-t", "-m", "m", "-b", "32", "--resample", "24")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    total = 0
    for f in sorted(os.listdir(OUT)):
        n = os.path.getsize(P(f)); total += n
        info = subprocess.run(["afinfo", P(f)], capture_output=True, text=True).stdout
        dur = next((l.split(":")[1].strip() for l in info.splitlines() if "estimated duration" in l), "?")
        fmt = next((l.split(":", 1)[1].strip() for l in info.splitlines() if "Data format" in l), "?")
        print("%-18s %7d B  %s s  %s" % (f, n, dur[:6], fmt[:60]))
    print("total %d bytes in %s" % (total, OUT))


if __name__ == "__main__":
    main()
