#!/usr/bin/env python3
"""Render an Ursas News episode (episode JSON -> MP4).

Usage: python3 video/render.py video/sample/episode.json -o out/episode.mp4

Scene layers, gesture commands (*right_arm_mid_welcom, *left_turn_head_mid, ...) and the
Ursas Index states are the same as in the web MVP (js/app-config.js, app.js).
"""
from scipy import ndimage
import argparse, base64, functools, json, os, urllib.request, math, random, re, subprocess, sys, tempfile, urllib.error, wave
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFont, ImageFilter

ROOT = Path(__file__).resolve().parent.parent
PUB = ROOT / 'public'
OUT_W, OUT_H = 1080, 1920          # vertical 9:16
SCENE_W, SCENE_H = 1024, 1536      # asset space
FPS = 25
HEAD_CENTER = (555, 650)

FONT_DIRS = ['/usr/share/fonts/opentype/inter', '/usr/share/fonts/truetype/dejavu']


@functools.lru_cache(maxsize=None)
def font(size, black=True):
    names = ['Inter-Black.otf', 'DejaVuSans-Bold.ttf'] if black else ['Inter-Bold.otf', 'DejaVuSans-Bold.ttf']
    for d in FONT_DIRS:
        for n in names:
            p = Path(d) / n
            if p.exists():
                return ImageFont.truetype(str(p), size)
    return ImageFont.load_default(size)


@functools.lru_cache(maxsize=None)
def media(path):
    """News screenshot/picture, loaded once and capped at 1000 px wide (inserts are drawn at that width)."""
    im = Image.open(path).convert('RGBA')
    if im.width > 1000:
        im = im.resize((1000, round(im.height * 1000 / im.width)), Image.LANCZOS)
    g = np.array(im.convert('L'), dtype=np.int16)
    # rows that are one flat colour bar a thin border: empty page space (ad slots, lazy images)
    blank = (np.abs(g - np.median(g, 1, keepdims=True)) > 12).sum(1) < g.shape[1] // 100
    keep = np.ones(len(g), bool)
    run = 0
    for y, b in enumerate(blank):  # squeeze every empty run to 40 px so the fly-over shows text, not white
        run = run + 1 if b else 0
        keep[y] = run <= 40
    return im if keep.all() else Image.fromarray(np.array(im)[keep])


def load(rel):
    return Image.open(PUB / rel).convert('RGBA')


def despeckle(im, keep=0.01):
    """Drop the cut-out debris around a layer: specks under `keep` of the largest piece and near-invisible
    alpha haze, which shows up as dots and smudges once the camera zooms in."""
    a = np.array(im)
    alpha = a[..., 3]
    alpha[alpha <= 8] = 0
    lab, n = ndimage.label(alpha > 0, structure=np.ones((3, 3)))
    if n > 1:
        sizes = ndimage.sum_labels(np.ones_like(alpha), lab, range(1, n + 1))
        alpha[np.isin(lab, 1 + np.nonzero(sizes < sizes.max() * keep)[0])] = 0
    return Image.fromarray(a)


def command_asset_map():
    """Read commandAssetMap from js/app-config.js so the web preview and the renderer share one map."""
    src = (ROOT / 'js/app-config.js').read_text(encoding='utf-8')
    block = src[src.index('commandAssetMap'):]
    block = block[:block.index('}')]
    return {k: v for k, v in re.findall(r"(\w+):\s*'([^']*)'", block)}


def bear_state(score):
    # Same thresholds as getUrsasIndexBearState in app.js.
    s = score or 0
    if s > 90: return 'Bearcalypse'
    if s > 50: return 'Extreme Bear'
    if s == 50: return 'Bear'
    if s > 30: return 'Calm Bear'
    if s > 10: return 'Still Bear'
    if s > 2: return 'Tiny Bear'
    return 'Invisible Bear'


def ursas_index(news):
    # Port of calculateUrsasIndex in app.js: bear vs bull strength -> 0..100.
    bear = sum(min(10, max(1, n.get('strength', 1))) for n in news if n.get('sentiment') == 'bearish')
    bull = sum(min(10, max(1, n.get('strength', 1))) for n in news if n.get('sentiment') == 'bullish')
    if bear + bull == 0:
        return 50
    return round(min(100, max(0, 50 + (bear - bull) / (bear + bull) * 50)))


# ---------------------------------------------------------------- speech

SENTENCE_PAUSE = 0.25


def parse_script(text):
    """Script -> chunks of speech split by pauses.

    '*cmd' tokens are gestures/actions, '*speak_pause 800' (or '*pause:800') stops the speech for 800 ms;
    commands right after a pause play during the silence (e.g. '*speak_pause 1200 *scratch_head').
    Returns [{'text': str, 'cmds': [(char_pos, cmd)], 'pause_after': seconds}].
    """
    chunks, cur = [], {'words': [], 'cmds': [], 'pause_after': 0.0}
    toks = text.split()
    i = 0
    while i < len(toks):
        tok = toks[i]
        if tok.startswith('*'):
            name, _, arg = tok[1:].partition(':')
            if name in ('speak_pause', 'pause'):
                if not arg and i + 1 < len(toks) and toks[i + 1].isdigit():
                    i += 1; arg = toks[i]
                cur['pause_after'] += int(arg or 500) / 1000
                chunks.append(cur)
                cur = {'words': [], 'cmds': [], 'pause_after': 0.0}
            else:
                cur['cmds'].append((len(' '.join(cur['words'])), name))
        else:
            cur['words'].append(tok)
            nxt = toks[i + 1] if i + 1 < len(toks) else ''
            # breathe after each sentence (not after abbreviations like U.S.) unless a pause is scripted
            if re.search(r'[.?!]$', tok) and not re.fullmatch(r'(?:[A-Z]\.)+', tok) and nxt and \
                    not nxt.startswith(('*speak_pause', '*pause')):
                cur['pause_after'] = SENTENCE_PAUSE
                chunks.append(cur)
                cur = {'words': [], 'cmds': [], 'pause_after': 0.0}
        i += 1
    chunks.append(cur)
    # commands at the very start of a chunk that follows a pause belong to that pause
    for prev, nxt in zip(chunks, chunks[1:]):
        lead = [c for c in nxt['cmds'] if c[0] == 0]
        nxt['cmds'] = [c for c in nxt['cmds'] if c[0] != 0]
        prev.setdefault('pause_cmds', []).extend(n for _, n in lead)
    return [dict(text=' '.join(c['words']), cmds=c['cmds'], pause_after=c['pause_after'],
                 pause_cmds=c.get('pause_cmds', [])) for c in chunks if c['words'] or c['pause_after'] or c.get('pause_cmds')]


# Combined actions on top of commandAssetMap: name -> [(limb, asset)]; 'wiggle' shakes the arm (scratching).
ACTIONS = {
    'scratch_head': [('right', 'public/arm/arm_right_high_head.webp'), ('head', 'public/head/head_right_low_tilt.webp'),
                     ('wiggle', 'right')],
    'finger_show': [('left', 'public/arm/arm_left_finger_show.webp')],
    'shrug': [('left', 'public/arm/arm_left_high.webp'), ('right', 'public/arm/arm_right_hi_open.webp')],
    'think': [('head', 'public/head/head_left_mid_turn.webp'), ('right', 'public/arm/arm_right_high_head.webp')],
}
# mild gestures added automatically when a long stretch of speech has none
AUTO_GESTURE_CHANCE = 0.45  # per sentence without a scripted gesture: lively, not twitchy
AUTO_GESTURES = ['right_arm_mid_open', 'left_arm_mid', 'right_turn_head_low', 'left_turn_head_mid',
                 'right_arm_low_open', 'right_tilt_head_low', 'finger_show']


def tts(text, path, voice):
    """Returns (pcm float32, rate, per-character start times or None)."""
    if voice.get('elevenlabs_voice_id'):
        try:  # key from ELEVENLABS_API_KEY, or injected by the cloud environment's network secret
            return tts_elevenlabs(text, voice, os.environ.get('ELEVENLABS_API_KEY'))
        except urllib.error.HTTPError as e:
            print(f'ElevenLabs failed ({e.code} {e.read()[:200]!r}), falling back to espeak', file=sys.stderr)
    # fallback without a key: espeak-ng robot voice, timing is estimated from character share
    subprocess.run(['espeak-ng', '-v', voice.get('espeak', 'en-us+m3'), '-s', str(voice.get('wpm', 165)),
                    '-p', str(voice.get('pitch', 30)), '-w', str(path), text], check=True)
    with wave.open(str(path)) as w:
        rate = w.getframerate()
        pcm = np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16).astype(np.float32) / 32768
    return pcm, rate, None


def tts_elevenlabs(text, voice, key):
    rate = 22050
    url = (f"https://api.elevenlabs.io/v1/text-to-speech/{voice['elevenlabs_voice_id']}/with-timestamps"
           f"?output_format=pcm_{rate}")
    body = {'text': text, 'model_id': voice.get('model_id', 'eleven_multilingual_v2'),
            'voice_settings': voice.get('settings', {})}
    headers = {'Content-Type': 'application/json', **({'xi-api-key': key} if key else {})}
    req = urllib.request.Request(url, json.dumps(body).encode(), headers)
    with urllib.request.urlopen(req, timeout=120) as r:
        res = json.load(r)
    pcm = np.frombuffer(base64.b64decode(res['audio_base64']), dtype='<i2').astype(np.float32) / 32768
    al = res.get('alignment') or {}
    starts = al.get('character_start_times_seconds')
    return pcm, rate, starts if starts and len(starts) == len(text) else None


# ---------------------------------------------------------------- cards

def fit_text(draw, text, box_w, box_h, max_size, black=True, lines_max=3):
    for size in range(max_size, 14, -2):
        f = font(size, black)
        words, lines, cur = text.split(), [], ''
        for w in words:
            t = (cur + ' ' + w).strip()
            if draw.textlength(t, font=f) <= box_w:
                cur = t
            else:
                lines.append(cur); cur = w
        lines.append(cur)
        if len(lines) <= lines_max and len(lines) * size * 1.15 <= box_h:
            return f, lines
    return font(14, black), [text]


def draw_centered(draw, box, text, max_size, fill, stroke=0, stroke_fill='black', black=True, lines_max=3):
    x0, y0, x1, y1 = box
    f, lines = fit_text(draw, text, x1 - x0, y1 - y0, max_size, black, lines_max)
    lh = f.size * 1.15
    y = y0 + ((y1 - y0) - lh * len(lines)) / 2
    for ln in lines:
        w = draw.textlength(ln, font=f)
        draw.text((x0 + (x1 - x0 - w) / 2, y), ln, font=f, fill=fill, stroke_width=stroke, stroke_fill=stroke_fill)
        y += lh


def cover(img, w, h):
    s = max(w / img.width, h / img.height)
    img = img.resize((max(w, round(img.width * s)), max(h, round(img.height * s))), Image.LANCZOS)
    l, t = (img.width - w) // 2, (img.height - h) // 2
    return img.crop((l, t, l + w, t + h))


def cramer_card(w, h, call):
    img = Image.new('RGBA', (w, h), (18, 22, 40, 255))
    d = ImageDraw.Draw(img)
    act, tick = call['action'].upper(), call['ticker'].upper()
    inv = 'SELL' if act in ('BUY', 'LIKES', 'OWN') else 'SELL HARDER'
    d.rectangle((0, 0, w, h * 0.16), fill=(250, 170, 40))
    draw_centered(d, (10, 0, w - 10, h * 0.16), 'INVERSE CRAMER INDEX', 60, (30, 20, 0))
    draw_centered(d, (20, h * 0.2, w - 20, h * 0.42), f'CRAMER: {act} {tick}', 90, (80, 230, 120))
    d.line((40, h * 0.31, w - 40, h * 0.31), fill=(230, 40, 40), width=10)
    draw_centered(d, (20, h * 0.46, w - 20, h * 0.72), f'URSAS: {inv} {tick}', 110, (255, 60, 60))
    cx, top = w / 2, h * 0.76
    d.polygon([(cx - 70, top), (cx + 70, top), (cx + 70, top + 60), (cx + 120, top + 60), (cx, h * 0.97),
               (cx - 120, top + 60), (cx - 70, top + 60)], fill=(230, 40, 40))
    return img


def index_card(w, h, score):
    img = Image.new('RGBA', (w, h), (18, 22, 40, 255))
    d = ImageDraw.Draw(img)
    d.rectangle((0, 0, w, h * 0.16), fill=(250, 170, 40))
    draw_centered(d, (10, 0, w - 10, h * 0.16), 'URSAS INDEX', 64, (30, 20, 0))
    draw_centered(d, (10, h * 0.18, w - 10, h * 0.5), str(score), 220, (255, 255, 255))
    draw_centered(d, (10, h * 0.5, w - 10, h * 0.64), bear_state(score).upper(), 80, (255, 90, 70))
    x0, x1, y0, y1 = w * 0.08, w * 0.92, h * 0.72, h * 0.84
    d.rounded_rectangle((x0, y0, x1, y1), 20, fill=(50, 55, 80))
    for i in range(100):  # green (calm) -> red (bearcalypse) gradient, filled up to score
        if i >= score: break
        c = (int(60 + 195 * i / 100), int(200 - 170 * i / 100), 60)
        d.rectangle((x0 + (x1 - x0) * i / 100, y0, x0 + (x1 - x0) * (i + 1) / 100 + 1, y1), fill=c)
    f = font(36, False)
    d.text((x0, y1 + 14), 'CALM', font=f, fill=(180, 180, 200))
    d.text((x1 - d.textlength('BEARCALYPSE', font=f), y1 + 14), 'BEARCALYPSE', font=f, fill=(180, 180, 200))
    return img


# ---------------------------------------------------------------- scene

class Scene:
    def __init__(self):
        self.amap = command_asset_map()
        self.backwall = load('base scene/backwall.webp').filter(ImageFilter.GaussianBlur(2.5))  # studio depth of field; also hides the smeared blocks in the skyline art
        self.board_logo = load('base scene/board_head_ursas.webp')
        self.board_head = load('base scene/board_head_empty.webp')
        self.board_frame = load('base scene/board_news.webp')
        self.body = despeckle(load('base scene/body-shirt.webp'))
        self.table = load('base scene/table.webp')
        self.fg = Image.new('RGBA', (SCENE_W, SCENE_H))
        for n in ('micphone', 'cap'):
            self.fg.alpha_composite(despeckle(load(f'base scene/{n}.webp')))
        self.layers = {}
        self.cache = {}
        self.sleeve = {n: self._sleeve(f'public/base scene/arm_base_{n}.webp') for n in ('left', 'right')}
        self.table = self._dark_desk_edge(self.table)
        self.mouth = {n: load(f'mounth/{n}.webp') for n in ('mounth_close_neitral', *MOUTH_SOFT, *MOUTH_LOUD)}
        self.mouth_cache = {}
        self.board_window = (70, 360, 950, 762)   # inner picture area of board_news.webp
        self.boards = {'logo': self._board_logo()}

    def layer(self, rel):
        if rel not in self.layers:  # rel is repo-relative, as in commandAssetMap
            im = despeckle(Image.open(ROOT / rel).convert('RGBA'))
            if rel.startswith('public/arm/'):
                im = self._tuck_sleeve(im)
            self.layers[rel] = erase_drawn_mouth(im, DRAWN_MOUTH[rel]) if rel in DRAWN_MOUTH else im
        return self.layers[rel]

    def _sleeve(self, rel):
        """The jacket side of a resting arm without its paw. A raised arm leaves that side of the torso empty
        (the background showed through between the jacket and the desk), so this fills it."""
        a = np.array(self.layer(rel))
        dark = (a[..., :3].mean(2) < 110) & (a[..., 3] > 128)
        paw = ndimage.binary_dilation(ndimage.binary_erosion(dark, iterations=5), iterations=9) & (a[..., 3] > 0)
        fill = np.median(a[(a[..., 3] > 200) & ~dark & ~paw][:, :3], 0)
        a[paw, :3] = fill  # sleeve cloth down to the desk, which hides the rest
        a[paw, 3] = 255
        return Image.fromarray(a)

    @staticmethod
    def _dark_desk_edge(table):
        """The desk's top outline is drawn in grey, which reads as a gap under the paws; make it the same
        near-black as every other outline."""
        a = np.array(table)
        top = np.argmax(a[..., 3] > 128, axis=0)
        for x in np.nonzero(a[..., 3].max(0) > 128)[0]:
            band = a[top[x]:top[x] + 9, x]
            grey = band[..., :3].mean(1) < 140
            band[grey, :3] = (26, 22, 30)
        return Image.fromarray(a)

    def _tuck_sleeve(self, im):
        """Raised arms end in a sleeve stub that pokes over the desk edge as a grey step; cut the stub at the
        desk so the sleeve goes behind it. Arms whose paw rests on the desk overlap it a lot and stay whole."""
        a = np.array(im)
        table = np.array(self.table)[..., 3]
        if ((a[..., 3] > 128) & (table > 128)).sum() > 4000:
            return im
        a[..., 3] = (a[..., 3].astype(np.uint16) * (255 - table) // 255).astype(np.uint8)
        return Image.fromarray(a)

    def _board_logo(self):
        b = Image.new('RGBA', (SCENE_W, SCENE_H))
        b.alpha_composite(self.board_logo)
        return b

    def add_board(self, key, title, picture):
        b = Image.new('RGBA', (SCENE_W, SCENE_H))
        b.alpha_composite(self.board_frame)
        x0, y0, x1, y1 = self.board_window
        if picture is not None:
            pic = picture.convert('RGBA')
            want = (y1 - y0) / (x1 - x0)
            if pic.height > pic.width * want:  # tall page screenshot: keep the headline at the top
                pic = pic.crop((0, 0, pic.width, round(pic.width * want)))
            b.alpha_composite(cover(pic, x1 - x0, y1 - y0), (x0, y0))
        b.alpha_composite(self.board_head)
        draw_centered(ImageDraw.Draw(b), (175, 195, 849, 335), title.upper(), 58, (255, 246, 207),
                      stroke=3, stroke_fill=(120, 69, 0), lines_max=2)
        self.boards[key] = b

    def compose(self, board, head, larm, rarm, dy=0, breath=0):
        key = (board, head, larm, rarm, dy, breath)
        if key not in self.cache:
            if len(self.cache) > 256:
                self.cache.clear()
            im = self.backwall.copy()
            im.alpha_composite(self.boards[board])
            # breathing lifts torso, head and arms together (moving only the torso opened gaps at the shoulders)
            up = lambda l, extra=0: l.crop((0, -(breath + extra), SCENE_W, SCENE_H - (breath + extra))) if breath + extra else l
            im.alpha_composite(up(self.body))
            im.alpha_composite(up(self.layer(head)))
            for side, arm in (('left', larm), ('right', rarm)):
                if not arm.endswith(f'arm_base_{side}.webp'):
                    im.alpha_composite(up(self.sleeve[side]))
            im.alpha_composite(self.table)  # paws lie on the desk, not under it
            im.alpha_composite(up(self.layer(larm)))
            im.alpha_composite(up(self.layer(rarm), dy))
            im.alpha_composite(self.fg)
            self.cache[key] = im
        return self.cache[key]

    def put_mouth(self, im, name, frame, pos):
        """Draw one sprite frame: centred horizontally and top-aligned (upper lip) on `pos`, using the
        mouth shape itself for alignment, since frames sit at different spots in their 100x100 cells."""
        key = (name, frame)
        if key not in self.mouth_cache:
            sheet = self.mouth[name]
            f = min(frame, sheet.width // 100 - 1)
            self.mouth_cache[key] = clean_mouth(sheet.crop((f * 100, 0, f * 100 + 100, 100)))
        fr, (cx, top) = self.mouth_cache[key]
        if fr is None:
            return
        im.alpha_composite(fr, (round(pos[0] - cx), round(pos[1] - top)))


# mouth position per head image (scene px); turned heads have their own drawn mouth
MOUTH_POS = {  # upper-lip anchor of the mouth sprite, per head image (scene px)
    'public/base scene/head-base.webp': (552, 680),
    'public/head/head_left_mid_turn.webp': (595, 668),
    'public/head/head_right_low_turn.webp': (509, 664),
    'public/head/head_right_high_turn.webp': (389, 668),
    'public/head/head_right_low_tilt.webp': (499, 664),
}
MOUTH_SIZE = 115
# turned heads have a mouth drawn in; it is painted over so only the sprite shows (no double mouth)
DRAWN_MOUTH = {h: (x + 8, y + 12) for h, (x, y) in MOUTH_POS.items() if 'head-base' not in h}


def components(mask):
    """Connected pixel groups (8-neighbour) of a small boolean mask, as lists of (y, x)."""
    h, w = mask.shape
    seen = np.zeros_like(mask)
    out = []
    for y, x in zip(*np.nonzero(mask)):
        if seen[y, x]:
            continue
        seen[y, x] = True
        stack, px = [(y, x)], []
        while stack:
            cy, cx = stack.pop()
            px.append((cy, cx))
            for ny in (cy - 1, cy, cy + 1):
                for nx in (cx - 1, cx, cx + 1):
                    if 0 <= ny < h and 0 <= nx < w and mask[ny, nx] and not seen[ny, nx]:
                        seen[ny, nx] = True
                        stack.append((ny, nx))
        out.append(px)
    return out


def clean_mouth(cell):
    """Remove stray dots from a 100x100 mouth frame, scale it, and return (image, (centre_x, top_y))
    of the main shape (the chin shine stays but does not move the anchor)."""
    a = np.array(cell)
    cs = components(a[..., 3] > 20)
    if not cs:
        return None, (0, 0)
    main = max(cs, key=len)
    for c in cs:
        if len(c) < 0.03 * len(main):  # dots, not the shine line under the lips
            ys, xs = zip(*c)
            a[list(ys), list(xs), 3] = 0
    ys, xs = zip(*main)
    k = MOUTH_SIZE / 100
    img = Image.fromarray(a).resize((round(100 * k), round(100 * k)), Image.LANCZOS)
    return img, ((min(xs) + max(xs) + 1) / 2 * k, min(ys) * k)


def erase_drawn_mouth(im, center):
    x, y = center
    rx, ry = 95, 30
    patch = im.crop((x - 30, y + ry + 6, x + 30, y + ry + 26)).convert('RGB')  # chin fur just below the mouth
    fur = tuple(int(np.median(np.asarray(patch)[..., c])) for c in range(3))
    mask = Image.new('L', im.size)
    ImageDraw.Draw(mask).ellipse((x - rx, y - ry, x + rx, y + ry), fill=255)
    mask = mask.filter(ImageFilter.GaussianBlur(8))
    im.paste(Image.new('RGBA', im.size, fur + (255,)), (0, 0), Image.composite(mask, Image.new('L', im.size), im.getchannel('A')))
    return im


# mouth sheets (frames go from widest to smallest); quiet syllables use narrow shapes, loud ones wide
MOUTH_SOFT = ['mounth_open_narrow', 'mounth_open_narrow_wider', 'mounth_open_oval_wide', 'mounth_open_lips_teeth']
MOUTH_LOUD = ['mounth_open_beauty', 'mounth_open_round', 'mounth_open_trapecia', 'mounth_open_round_full',
              'mounth_open_rect_teeth', 'mounth_open_mid_teeth', 'mounth_open_oval_black', 'mounth_open_trapecia_noteeth']


def ease(t):
    t = max(0.0, min(1.0, t))
    return t * t * (3 - 2 * t)


def ease_out(t):
    t = max(0.0, min(1.0, t))
    return 1 - (1 - t) ** 3


CAMERAS = {
    # name: (zoom_from, zoom_to, center_from, center_to, duration_s or None = whole segment, easing)
    'static': (1.0, 1.0, None, None, None, ease),
    'push_in': (1.0, 1.35, None, HEAD_CENTER, None, ease),
    'pull_out': (1.45, 1.0, HEAD_CENTER, None, None, ease),
    'snap_out': (2.3, 1.0, HEAD_CENTER, None, 0.7, ease_out),
    'slow_push': (1.0, 1.1, None, (SCENE_W / 2, HEAD_CENTER[1]), None, ease),  # stays centred so the board title fits
}


def camera_box(name, t, dur):
    zf, zt, cf, ct, d, fn = CAMERAS[name]
    k = fn(t / (d or dur or 1))
    base = (SCENE_W / 2, SCENE_H / 2)
    cf, ct = cf or base, ct or base
    z = zf + (zt - zf) * k
    cx = cf[0] + (ct[0] - cf[0]) * k
    cy = cf[1] + (ct[1] - cf[1]) * k
    vh = SCENE_H / z
    vw = vh * OUT_W / OUT_H
    x0 = min(max(cx - vw / 2, 0), SCENE_W - vw)
    y0 = min(max(cy - vh / 2, 0), SCENE_H - vh)
    return (x0, y0, x0 + vw, y0 + vh)


# ---------------------------------------------------------------- overlays

def lower_third(frame, source, t):
    k = ease_out(t / 0.4)
    d = ImageDraw.Draw(frame)
    y = 1330
    x = -700 + 740 * k
    d.rectangle((x, y, x + 680, y + 70), fill=(200, 25, 35))
    d.text((x + 24, y + 12), 'SOURCE', font=font(40), fill='white')
    d.rectangle((x + 220, y + 8, x + 672, y + 62), fill='white')
    d.text((x + 236, y + 14), source.upper()[:20], font=font(36), fill=(20, 20, 30))


def top_bug(frame, tick_text, t):
    d = ImageDraw.Draw(frame)
    d.rectangle((0, 0, OUT_W, 64), fill=(15, 18, 32))
    d.rectangle((0, 0, 260, 64), fill=(250, 170, 40))
    d.text((18, 12), 'URSAS NEWS', font=font(36), fill=(30, 20, 0))
    if int(t * 2) % 2 == 0:
        d.ellipse((282, 22, 302, 42), fill=(230, 40, 40))
    d.text((312, 14), 'LIVE', font=font(32), fill='white')
    strip = Image.new('RGBA', (OUT_W - 400, 64), (15, 18, 32, 255))
    f = font(30, False)
    w = d.textlength(tick_text, font=f)
    off = (t * 140) % (w + strip.width)
    ImageDraw.Draw(strip).text((strip.width - off, 16), tick_text, font=f, fill=(255, 120, 110))
    frame.alpha_composite(strip, (400, 0))


def subtitle(frame, text):
    if not text:
        return
    d = ImageDraw.Draw(frame)
    draw_centered(d, (50, 1480, OUT_W - 50, 1760), text.upper(), 96, (255, 230, 60), stroke=8, lines_max=2)


def stamp(frame, t, label='BEARISH CONFIRMED'):
    k = ease_out(t / 0.35)
    s = 2.2 - 1.2 * k
    card = Image.new('RGBA', (900, 220))
    d = ImageDraw.Draw(card)
    d.rounded_rectangle((8, 8, 892, 212), 24, outline=(230, 30, 40), width=14)
    draw_centered(d, (30, 20, 870, 200), label, 96, (230, 30, 40), lines_max=1)
    card = card.resize((int(900 * s), int(220 * s)), Image.LANCZOS).rotate(-8, expand=True, resample=Image.BICUBIC)
    card.putalpha(card.getchannel('A').point(lambda a: int(a * min(1, k * 1.5))))
    frame.alpha_composite(card, ((OUT_W - card.width) // 2, 980 - card.height // 2))


def blit(frame, img, x, y):
    """alpha_composite that tolerates images hanging off the frame edges."""
    x, y = int(x), int(y)
    box = (max(0, -x), max(0, -y), min(img.width, frame.width - x), min(img.height, frame.height - y))
    if box[2] > box[0] and box[3] > box[1]:
        frame.alpha_composite(img.crop(box), (max(0, x), max(0, y)))


_BG = {}  # blurred backdrop per insert image


def fullscreen_insert(frame, img, t, dur, mode):
    """News-style insert: quick zoom-in entry, then pan down the screenshot (fly-over) or Ken Burns."""
    img = img if img.mode == 'RGBA' else img.convert('RGBA')
    if id(img) not in _BG:
        bg = cover(img, OUT_W, OUT_H).filter(ImageFilter.GaussianBlur(30))
        bg.alpha_composite(Image.new('RGBA', (OUT_W, OUT_H), (0, 0, 0, 120)))
        _BG[id(img)] = bg
    frame.alpha_composite(_BG[id(img)])
    k = t / dur
    if mode == 'scroll':     # fly-over down the page screenshot
        w = 1000
        sh = img.resize((w, round(img.height * w / img.width)), Image.LANCZOS)
        view_h = 1200
        z = 1.25 - 0.25 * ease_out(t / 0.5)
        y = max(0, (sh.height - view_h)) * ease(k)
        crop = sh.crop((0, y, w, y + min(view_h, sh.height)))
        crop = crop.resize((int(crop.width * z), int(crop.height * z)), Image.LANCZOS)
        blit(frame, crop.convert('RGBA'), (OUT_W - crop.width) // 2, 260 + (1200 - crop.height) // 2)
    else:                    # Ken Burns close-up of the article picture
        z = 1.0 + 0.2 * k
        w = int(1000 * z)
        pic = cover(img.convert('RGBA'), 1000, 760).resize((w, int(760 * z)), Image.LANCZOS)
        frame.alpha_composite(pic.crop(((w - 1000) // 2, (pic.height - 760) // 2, (w - 1000) // 2 + 1000,
                                        (pic.height - 760) // 2 + 760)), (40, 500))
    if t < 0.08:  # flash on entry
        frame.alpha_composite(Image.new('RGBA', (OUT_W, OUT_H), (255, 255, 255, int(255 * (1 - t / 0.08)))))


# ---------------------------------------------------------------- episode

def build_timeline(ep, scene, tmp):
    voice = ep.get('voice', {})
    segs, audio, rate, cursor = [], [], 22050, 0.0
    news_items = [s for s in ep['segments'] if s['type'] == 'news']
    for i, seg in enumerate(ep['segments']):
        lead = 1.6 if seg['type'] == 'intro' else 0.35  # intro: let the opening sting play first
        t, pcm_parts, words, events, talk = lead, [np.zeros(int(lead * rate))], [], [], []
        for j, ch in enumerate(parse_script(seg['text'])):
            if ch['text']:
                pcm, rate, starts = tts(ch['text'], tmp / f'seg{i}_{j}.wav', {**voice, **seg.get('voice', {}),
                                        'settings': {**voice.get('settings', {}), **seg.get('voice', {}).get('settings', {})}})
                d = len(pcm) / rate
                n = max(1, len(ch['text']))

                def at(p, d=d, n=n, starts=starts):  # time of character p: TTS timestamps, else character share
                    return starts[min(p, len(starts) - 1)] if starts else d * p / n
                pos = 0
                for w in ch['text'].split():
                    words.append((w, t + at(pos), t + at(pos + len(w)))); pos += len(w) + 1
                cmds = ch['cmds']
                if not cmds and (d > 4 or random.random() < AUTO_GESTURE_CHANCE):
                    cmds = [(n // 3, random.choice(AUTO_GESTURES))]
                events += [(cursor + t + at(p), c) for p, c in cmds]
                talk.append((t, t + d))
                pcm_parts.append(pcm); t += d
            events += [(cursor + t + 0.05, c) for c in ch['pause_cmds']]
            if ch['pause_after']:
                pcm_parts.append(np.zeros(int(ch['pause_after'] * rate))); t += ch['pause_after']
        speech = t - lead
        tail = {'news': 0.6, 'outro': 2.6}.get(seg['type'], 0.35)  # outro: room for the closing sting
        dur = lead + speech + tail + (1.4 if seg['type'] == 'news' else 0)  # room for the BEARISH stamp
        board = 'logo'
        if seg['type'] == 'news':
            pic = seg.get('image') or seg.get('screenshot')
            board = f'news{i}'
            scene.add_board(board, seg['title'], media(pic) if pic else None)
        elif seg['type'] == 'cramer':
            board = f'cramer{i}'
            seg['_card'] = cramer_card(880, 1000, seg['call'])
            scene.add_board(board, 'Inverse Cramer', None)  # the card itself is shown full screen
        elif seg['type'] == 'index':
            score = seg.get('score', ursas_index(news_items))
            if 'score' not in seg and 'fear_greed' in seg:  # blend news mood with market fear (0 = extreme fear)
                score = round((score + 100 - seg['fear_greed']) / 2)
            seg['score'] = score
            seg['_card'] = index_card(880, 1000, score)
            board = f'index{i}'
            scene.add_board(board, 'Ursas Index', None)
        segs.append(dict(seg=seg, start=cursor, dur=dur, lead=lead, speech=speech, words=words,
                         events=events, talk=talk, board=board))
        pcm_parts.append(np.zeros(int((dur - t) * rate)))
        audio += pcm_parts
        cursor += dur
    return segs, np.concatenate(audio), rate, cursor


def soundtrack(segs, voice, rate, music=True):
    """Voice + music bed ducked under speech + stings and effects at the same moments the picture uses."""
    import audio as sfx  # video/audio.py
    n = len(voice)
    out = voice.copy()

    def add(x, t, gain):
        i = int(t * rate)
        if 0 <= i < n:
            out[i:i + len(x)] += gain * x[:n - i]

    speech = np.convolve(np.abs(voice), np.ones(int(0.3 * rate)) / (0.3 * rate), mode='same')
    duck = 1 - 0.75 * np.clip(speech / (np.percentile(speech, 90) or 1), 0, 1)  # music steps back under the voice
    last = segs[-1]
    if music:  # news-package music only at the edges and between stories, not under the whole show
        theme, hit = sfx.news_theme(rate)
        fade = np.ones(len(theme))
        fade[int((hit - 0.5) * rate):] = 0  # opening: the theme runs under the greeting, its final hit is not used
        fade = np.convolve(fade, np.ones(int(0.8 * rate)) / (0.8 * rate), mode='same')
        bed = np.zeros(n)
        bed[:min(n, len(theme))] = (theme * fade)[:n]
        end_t = last['start'] + last['lead'] + last['speech'] + 0.3  # closing: the final hit lands as he finishes
        i = int((end_t - hit) * rate)
        bed[max(0, i):i + len(theme)] += theme[max(0, -i):n - i] if i < n else 0
        out += 0.3 * bed * duck
        bump, bhit = sfx.bumper(rate)
        for sg in segs[1:-1]:  # stinger on each 'next story' and card change
            add(bump, sg['start'] - bhit + 0.15, 0.22)
    for sg in segs:
        st, ld, sp = sg['start'], sg['lead'], sg['speech']
        if sg['seg']['type'] == 'news':
            add(sfx.whoosh(rate), st + ld + sp * 0.22 - 0.25, 0.35)
            add(sfx.thud(rate), st + sg['dur'] - 1.9 + 0.3, 0.6)  # stamp lands
        elif sg['seg'].get('_card'):
            add(sfx.whoosh(rate), st + ld + sp * 0.25 - 0.25, 0.35)
    return out / max(1, np.abs(out).max() / 0.98)


def render(ep_path, out_path):
    ep = json.loads(Path(ep_path).read_text(encoding='utf-8'))
    ep_dir = Path(ep_path).resolve().parent
    for s in ep['segments']:  # paths in the episode are relative to the episode file
        for k in ('image', 'screenshot'):
            if s.get(k):
                s[k] = str(ep_dir / s[k])
    random.seed(ep.get('seed', 1))
    scene = Scene()
    tmp = Path(tempfile.mkdtemp())
    segs, audio, rate, total = build_timeline(ep, scene, tmp)

    # per-frame audio level for lip-sync
    spf = rate / FPS
    nfr = int(total * FPS)
    level = np.array([np.sqrt(np.mean(audio[int(i * spf):int((i + 1) * spf)] ** 2) + 1e-9) for i in range(nfr)])
    level = level / (np.percentile(level, 98) or 1)

    mix = soundtrack(segs, audio, rate, ep.get('music', True))
    wav = tmp / 'mix.wav'
    with wave.open(str(wav), 'wb') as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(rate)
        w.writeframes((np.clip(mix, -1, 1) * 32767).astype(np.int16).tobytes())

    Path(out_path).parent.mkdir(parents=True, exist_ok=True)
    ff = subprocess.Popen(['ffmpeg', '-y', '-loglevel', 'error', '-f', 'rawvideo', '-pix_fmt', 'rgb24',
                           '-s', f'{OUT_W}x{OUT_H}', '-r', str(FPS), '-i', '-', '-i', str(wav),
                           '-c:v', 'libx264', '-preset', 'veryfast', '-crf', '20', '-pix_fmt', 'yuv420p',
                           '-c:a', 'aac', '-b:a', '128k', '-shortest', str(out_path)], stdin=subprocess.PIPE)

    base_head = 'public/base scene/head-base.webp'
    pose = {'head': (base_head, 0), 'left': ('public/base scene/arm_base_left.webp', 0),
            'right': ('public/base scene/arm_base_right.webp', 0), 'wiggle': (None, 0)}
    hold = 2.4
    variant, was_open = 'mounth_open_beauty', False
    ticker = ep.get('ticker', 'BEARS ARE HERE TO STAY')

    for fi in range(nfr):
        t = fi / FPS
        sg = next(s for s in segs if s['start'] <= t < s['start'] + s['dur'] or s is segs[-1])
        seg, lt = sg['seg'], t - sg['start']

        # gestures: each command holds `hold` seconds, then the limb returns to base
        for et, c in sg['events']:
            if et <= t < et + 1 / FPS:
                if c in ACTIONS:
                    for limb, asset in ACTIONS[c]:
                        pose[limb] = (asset, t)
                elif scene.amap.get(c):
                    limb = 'head' if 'head' in c else ('left' if c.startswith('left') else 'right')
                    pose[limb] = (scene.amap[c], t)
        for limb, default in (('head', base_head), ('left', 'public/base scene/arm_base_left.webp'),
                              ('right', 'public/base scene/arm_base_right.webp'), ('wiggle', None)):
            if pose[limb][0] != default and t - pose[limb][1] > hold:
                pose[limb] = (default, t)

        speaking = any(a <= lt < b for a, b in sg['talk'])
        dy = int(round(math.sin(t * 2 * math.pi * 4))) * 6 if pose['wiggle'][0] else 0  # scratching
        breath = -round(1 + math.sin(t * 2 * math.pi / 3.5)) * 2  # 0, -2 or -4 px, one breath every 3.5 s
        key = (sg['board'], pose['head'][0], pose['left'][0], pose['right'][0])
        im = scene.compose(*key, dy, breath).copy()
        lv = level[fi] if speaking else 0
        mpos = MOUTH_POS.get(pose['head'][0], MOUTH_POS[base_head])
        mpos = (mpos[0], mpos[1] + breath)
        if lv > 0.18:
            if not was_open:
                variant = random.choice(MOUTH_SOFT if lv < 0.5 else MOUTH_LOUD)
            n = scene.mouth[variant].width // 100
            scene.put_mouth(im, variant, int((1 - min(lv, 1)) * (n - 1)), mpos)
            was_open = True
        else:  # closed sprite on every head: drawn mouths are erased
            scene.put_mouth(im, 'mounth_close_neitral', 0, mpos)
            was_open = False

        cam = seg.get('camera') or ('slow_push' if seg['type'] == 'news' else 'static')
        frame = im.resize((OUT_W, OUT_H), Image.BILINEAR, box=camera_box(cam, lt, sg['dur']))

        # inserts during news: page screenshot fly-over, then picture close-up
        if seg['type'] == 'news' and not speaking and sg['lead'] < lt < sg['lead'] + sg['speech']:
            lower_third(frame, seg['source'], lt)  # mid-speech pause: keep the bear on screen for his action
        elif seg['type'] == 'news':
            a, b, c = sg['lead'] + sg['speech'] * 0.22, sg['lead'] + sg['speech'] * 0.55, sg['lead'] + sg['speech'] * 0.8
            if seg.get('screenshot') and a <= lt < b:
                fullscreen_insert(frame, media(seg['screenshot']), lt - a, b - a, 'scroll')
            elif seg.get('image') and b <= lt < c:
                fullscreen_insert(frame, media(seg['image']), lt - b, c - b, 'kenburns')
            lower_third(frame, seg['source'], lt)
            if lt > sg['dur'] - 1.9:
                stamp(frame, lt - (sg['dur'] - 1.9), seg.get('verdict', 'BEARISH CONFIRMED'))
        elif seg.get('_card') and sg['lead'] + sg['speech'] * 0.25 <= lt < sg['lead'] + sg['speech'] * 0.75:
            st = lt - (sg['lead'] + sg['speech'] * 0.25)
            frame.alpha_composite(Image.new('RGBA', (OUT_W, OUT_H), (10, 12, 24, 255)))
            card = seg['_card'].resize((1000, 1136), Image.LANCZOS)
            frame.alpha_composite(card, (40, 380 + int(60 * (1 - ease_out(st / 0.4)))))
            if st < 0.08:
                frame.alpha_composite(Image.new('RGBA', (OUT_W, OUT_H), (255, 255, 255, int(255 * (1 - st / 0.08)))))

        top_bug(frame, ticker, t)
        if speaking:  # big subtitles for X: 4-word groups following the word timing
            idx = max((k for k, w in enumerate(sg['words']) if w[1] <= lt), default=0)
            g = idx // 4 * 4
            subtitle(frame, ' '.join(w[0] for w in sg['words'][g:g + 4]))
        if ep.get('watermark'):
            ImageDraw.Draw(frame).text((20, OUT_H - 50), ep['watermark'], font=font(28, False), fill=(255, 255, 255))
        ff.stdin.write(frame.convert('RGB').tobytes())

    ff.stdin.close()
    ff.wait()
    print(f'{out_path}: {total:.1f}s, {nfr} frames')


if __name__ == '__main__':
    ap = argparse.ArgumentParser()
    ap.add_argument('episode')
    ap.add_argument('-o', '--out', default='out/episode.mp4')
    a = ap.parse_args()
    render(a.episode, a.out)
