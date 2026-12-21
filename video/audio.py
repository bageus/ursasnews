"""Procedural news theme, stingers and sound effects (no third-party audio, so no licensing questions)."""
import numpy as np

A4 = 440.0


def note(n):
    """Semitones from A4 -> Hz."""
    return A4 * 2 ** (n / 12)


def env(n, rate, attack=0.01, release=0.3):
    t = np.arange(n) / rate
    e = np.minimum(1, t / max(attack, 1e-4))
    return e * np.exp(-t / release)


def saw(freq, n, rate):
    t = np.arange(n) / rate
    return 2 * ((t * freq) % 1) - 1


def lowpass(x, alpha):
    """One-pole low-pass, alpha in (0, 1]."""
    from scipy.signal import lfilter
    return lfilter([alpha], [1, alpha - 1], x)


def reverb(x, rate, tail=0.7, mix=0.25):
    from scipy.signal import fftconvolve
    t = np.arange(int(tail * 3 * rate)) / rate
    ir = np.random.default_rng(11).uniform(-1, 1, len(t)) * np.exp(-t / tail * 3)
    wet = fftconvolve(x, lowpass(ir, 0.3))[:len(x)]
    return x + mix * wet / (np.abs(wet).max() or 1) * np.abs(x).max()


def brass(semis, n, rate, swell=0.06, decay=0.9):
    """Detuned saw stack with a quick swell: the bold chord stab of a TV news package."""
    t = np.arange(n) / rate
    x = sum(saw(note(s) * d, n, rate) for s in semis for d in (0.996, 1.0, 1.004))
    x = lowpass(x, 0.18) * np.minimum(1, t / swell) * np.exp(-t / decay)
    return x / len(semis)


def bell(semi, n, rate):
    t = np.arange(n) / rate
    f = note(semi)
    return (np.sin(2 * np.pi * f * t) + 0.35 * np.sin(2 * np.pi * 3 * f * t) * np.exp(-t * 6)) * np.exp(-t * 3)


def timpani(n, rate):
    t = np.arange(n) / rate
    x = np.sin(2 * np.pi * (62 + 30 * np.exp(-t * 20)) * t) * np.exp(-t * 4)
    return x + np.random.default_rng(5).uniform(-1, 1, n) * np.exp(-t * 60) * 0.3


def _put(out, x, t, rate, gain=1.0):
    i = int(t * rate)
    if 0 <= i < len(out):
        out[i:i + len(x)] += gain * x[:len(out) - i]


# D minor news drama: Dm - Bb - C - A, then the big final hit
_CHORDS = [(-7, -4, 0), (-11, -7, -4), (-9, -5, -2), (-12, -8, -5)]
_MELODY = [5, 8, 12, 8, 1, 5, 8, 5, 3, 7, 10, 7, 0, 4, 7, 12]  # semis above A4 range, 8ths, one 4-note figure a bar


def news_theme(rate, bars=4, bpm=120):
    """Opening/closing theme (~bars*2 s + 2.5 s tail): 16th pulse, timpani, brass stabs, bell arpeggio, final hit.
    Returns (audio, time of the final hit in s)."""
    beat = 60 / bpm
    hit_t = bars * 4 * beat
    out = np.zeros(int((hit_t + 3) * rate))
    for b in range(bars):
        t0 = b * 4 * beat
        ch = _CHORDS[b % 4]
        _put(out, brass([c - 12 for c in ch] + [ch[0]], int(4 * beat * rate), rate), t0, rate, 0.8)
        _put(out, timpani(int(1.2 * rate), rate), t0, rate, 0.9)
        for k in range(16):  # pulse
            ln = int(0.12 * rate)
            pl = lowpass(saw(note(ch[0] - 24), ln, rate), 0.25) * env(ln, rate, 0.002, 0.05)
            _put(out, pl, t0 + k * beat / 4, rate, 0.5 if k % 4 else 0.8)
        for k in range(4):
            _put(out, bell(_MELODY[(b * 4 + k) % 16], int(0.8 * rate), rate), t0 + (k * 2 + 1) * beat / 2, rate, 0.35)
    for k in range(8):  # timpani roll into the hit
        _put(out, timpani(int(0.4 * rate), rate), hit_t - beat + k * beat / 8, rate, 0.25 + 0.06 * k)
    _put(out, brass([-19, -12, -7, -4, 0], int(2.8 * rate), rate, 0.02, 1.0), hit_t, rate, 1.6)
    _put(out, timpani(int(2 * rate), rate), hit_t, rate, 1.2)
    out = reverb(out, rate)
    return out / np.abs(out).max(), hit_t


def bumper(rate, bpm=120):
    """Short 'next story' stinger (~2.6 s): one bar of rising pulse into a brass hit. Returns (audio, hit time)."""
    beat = 60 / bpm
    hit_t = 2 * beat
    out = np.zeros(int((hit_t + 1.8) * rate))
    for k in range(8):
        ln = int(0.12 * rate)
        pl = lowpass(saw(note(-31 + (k // 4) * 2), ln, rate), 0.25) * env(ln, rate, 0.002, 0.05)
        _put(out, pl, k * beat / 4, rate, 0.3 + 0.07 * k)
    _put(out, brass([-19, -12, -7, -3], int(1.6 * rate), rate, 0.02, 0.5), hit_t, rate, 1.2)
    _put(out, timpani(int(1.2 * rate), rate), hit_t, rate, 1.0)
    out = reverb(out, rate, 0.5)
    return out / np.abs(out).max(), hit_t


def whoosh(rate, seconds=0.6):
    n = int(seconds * rate)
    noise = np.random.default_rng(7).uniform(-1, 1, n)
    t = np.arange(n) / n
    sweep = lowpass(noise, 0.02) * 6 + (noise - lowpass(noise, 0.5)) * 0.5 * t
    shape = np.sin(np.pi * t) ** 2
    return sweep * shape / (np.abs(sweep * shape).max() or 1)


def thud(rate):
    n = int(0.5 * rate)
    t = np.arange(n) / rate
    x = np.sin(2 * np.pi * (45 + 80 * np.exp(-t * 25)) * t) * np.exp(-t * 7)
    x += np.random.default_rng(3).uniform(-1, 1, n) * np.exp(-t * 40) * 0.4
    return x / np.abs(x).max()


def sting(rate, rising=True):
    """News sting: whoosh into a brassy minor hit with a timpani-like boom."""
    w = whoosh(rate, 0.7)
    n = int(2.2 * rate)
    hit = np.zeros(n)
    for s in (-24, -12, -9, -5, 0):
        hit += saw(note(s), n, rate) * (0.5 if s < -12 else 0.25)
    hit = lowpass(hit, 0.15) * env(n, rate, 0.01, 0.6)
    hit += np.concatenate([thud(rate), np.zeros(n - int(0.5 * rate))]) * 0.9
    hit /= np.abs(hit).max()
    out = np.concatenate([w * 0.5, hit]) if rising else np.concatenate([hit, w * 0.3])
    return out


if __name__ == '__main__':  # self-check: shapes and no clipping
    r = 22050
    for x in (whoosh(r), thud(r), sting(r), sting(r, False), news_theme(r)[0], bumper(r)[0]):
        assert x.ndim == 1 and len(x) > 0 and np.abs(x).max() <= 1.0001
    print('ok')
