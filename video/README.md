# Ursas News video renderer (prototype)

`episode.json` -> vertical 1080x1920 MP4 with the bear host, camera moves, gestures, lip-sync,
news board, screenshot fly-over, source lower-third, BEARISH CONFIRMED stamp, Inverse Cramer and
Ursas Index cards, ticker and big English subtitles (for X).

```bash
sudo apt-get install -y espeak-ng ffmpeg   # prototype voice
pip install pillow numpy
python3 video/render.py video/sample/episode.json -o out/episode.mp4
```

## Voice

With `ELEVENLABS_API_KEY` set, speech comes from ElevenLabs (`voice` in the episode: voice id, model,
settings) with per-character timestamps for subtitles, gestures and pauses. Without the key it falls
back to the espeak-ng robot voice. Self-check: `python3 video/test_render.py`.

## Script commands

Inside `text`, tokens starting with `*` are not spoken:

- every command from `commandAssetMap` in `js/app-config.js` (`*right_arm_mid_welcom`, `*left_turn_head_mid`, ...);
  a gesture holds ~2.4 s, then the limb returns to base;
- combined actions: `*scratch_head`, `*think`, `*shrug`, `*finger_show`;
- `*speak_pause 1200` stops speech for 1.2 s; commands right after it play during the silence:
  `Margin debt is at a record too. Wait. *speak_pause 1400 *scratch_head Record highs, on record debt?`

Long stretches without gestures get one mild automatic gesture.

## Segment types

`intro`, `news` (`title`, `source`, `screenshot`, `image`, `sentiment`, `strength`), `cramer` (`call`),
`index` (`score`, or computed from news sentiment like `calculateUrsasIndex`), `outro`.
Cameras: `static`, `push_in`, `pull_out`, `snap_out`, `slow_push`.

The sample uses a made-up article page (`sample/article.html`) and is watermarked as test data.
