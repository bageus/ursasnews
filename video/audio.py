"""Procedural news music bed and sound effects (no third-party audio, so no licensing questions)."""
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
    # one-pole low-pass, alpha in (0, 1]; vectorised via cumulative filter is not exact, so loop on a downsampled copy
    y = np.empty_like(x)
    acc = 0.0
    for i, v in enumerate(x):
        acc += alpha * (v - acc)
        y[i] = acc
    return y


def music_bed(seconds, rate, bpm=96):
    """Tense minor loop: Am - F - Dm - E pad, soft kick on every beat, ticking hats on eighths."""
    n = int(seconds * rate)
    out = np.zeros(n)
    beat = 60 / bpm
    bar = beat * 4
    chords = [[-12, -9, -5], [-16, -12, -9], [-19, -16, -12], [-17, -13, -10]]  # Am F Dm E (below A4)
    t_bar = 0.0
    k = 0
    while t_bar < seconds:
        i0, ln = int(t_bar * rate), int(bar * rate)
        seg = np.zeros(ln)
        for s in chords[k % 4]:
            seg += 0.18 * saw(note(s), ln, rate) + 0.12 * np.sin(2 * np.pi * note(s - 12) * np.arange(ln) / rate)
        seg *= np.minimum(1, np.arange(ln) / (0.3 * rate)) * np.minimum(1, (ln - np.arange(ln)) / (0.3 * rate))
        end = min(n, i0 + ln)
        out[i0:end] += seg[:end - i0]
        t_bar += bar
        k += 1
    out = lowpass(out, 0.06)  # soften the saw pad
    tb = 0.0
    j = 0
    while tb < seconds:  # drums
        i = int(tb * rate)
        kl = int(0.25 * rate)
        tt = np.arange(kl) / rate
        kick = np.sin(2 * np.pi * (50 + 60 * np.exp(-tt * 30)) * tt) * np.exp(-tt * 12) * 0.9
        out[i:i + kl] += kick[:max(0, min(kl, n - i))]
        for h in (0, beat / 2):
            hi = int((tb + h) * rate)
            hl = int(0.04 * rate)
            hat = np.random.default_rng(j).uniform(-1, 1, hl) * np.exp(-np.arange(hl) / rate * 90) * 0.12
            hat = hat - lowpass(hat, 0.3)
            out[hi:hi + hl] += hat[:max(0, min(hl, n - hi))]
            j += 1
        tb += beat
    return out / (np.abs(out).max() or 1)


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
    for x in (music_bed(5, r), whoosh(r), thud(r), sting(r), sting(r, False)):
        assert x.ndim == 1 and len(x) > 0 and np.abs(x).max() <= 1.0001
    print('ok')
