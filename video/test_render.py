"""python3 video/test_render.py"""
import base64, io, json, sys
from pathlib import Path
from unittest import mock

import numpy as np

sys.path.insert(0, str(Path(__file__).parent))
import render

chunks = render.parse_script('Hi there. *speak_pause 900 *scratch_head Wait *left_arm_high what?')
assert [c['text'] for c in chunks] == ['Hi there.', 'Wait what?']
assert chunks[0]['pause_after'] == 0.9 and chunks[0]['pause_cmds'] == ['scratch_head']
assert chunks[1]['cmds'] == [(4, 'left_arm_high')]
c2 = render.parse_script('The U.S. fell. Then rose.')
assert [c['text'] for c in c2] == ['The U.S. fell.', 'Then rose.'] and c2[0]['pause_after'] == render.SENTENCE_PAUSE

text = 'Hi bear'
fake = {'audio_base64': base64.b64encode(np.zeros(2205, '<i2').tobytes()).decode(),
        'alignment': {'character_start_times_seconds': [i * 0.01 for i in range(len(text))]}}
with mock.patch.dict('os.environ', {'ELEVENLABS_API_KEY': 'k'}), \
        mock.patch('urllib.request.urlopen', return_value=io.BytesIO(json.dumps(fake).encode())) as op:
    pcm, rate, starts = render.tts(text, None, {'elevenlabs_voice_id': 'v', 'settings': {'speed': 0.96}})
req = op.call_args[0][0]
assert '/v/with-timestamps?output_format=pcm_22050' in req.full_url
assert json.loads(req.data)['voice_settings'] == {'speed': 0.96}
assert rate == 22050 and len(pcm) == 2205 and starts[3] == 0.03
print('ok')
