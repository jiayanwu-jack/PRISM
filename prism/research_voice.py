"""Optional browser speech when research, matching, deck evaluation or a reply sync ends."""
import json

import streamlit as st
from sqlalchemy import or_, select
from prism.access import cloud_mode

from sourcing.domain import now
from sourcing.store import jobs
from sourcing.usage_alerts import limit_events


ACTIVE = {'queued', 'running'}
TERMINAL = {'completed', 'partial', 'failed'}
# Each alert has its own switch in Settings. The phrase is played when it is turned on.
ALERTS = {
    'research': ('Research', 'When a research run finishes or fails.', 'Research complete.'),
    'enrichment': ('Profile enrichment', 'When profile enrichment finishes or fails.', 'Profile enrichment complete.'),
    'limit': ('Usage limits', 'When research reaches a usage limit.', 'Usage limit reached.'),
    'reply_sync': ('Reply sync', 'When a reply sync finishes.', 'Reply sync complete.'),
    'matching': ('Matching', 'When matching finishes or fails.', 'Matching complete.'),
    'decks': ('Deck evaluation', 'When all waiting decks are scored, or scoring fails or is paused by a problem.',
              'Deck evaluation complete.'),
}
# Matching and deck evaluation run inside this process, so there is nothing to follow until their page was opened.
_stores = {}


def follow(kind, url, store):
    """Let every session hear about the work in this matching or deck evaluation store."""
    _stores[kind, url] = store
    return store


def messages(run, since):
    status = run['status']
    if status not in ACTIVE | TERMINAL:
        return []
    if status in TERMINAL and (run.get('finished_at') or run.get('updated_at') or '') < since:
        return []
    identifier = run['id']
    has_limit = bool(limit_events(run))
    alerts = [{'id': identifier + ':limit', 'kind': 'limit', 'text': 'Usage limit reached.'}] if has_limit else []
    kind = 'enrichment' if run.get('kind') == 'contact' or run.get('enrichment_mode') else 'research'
    paused = has_limit and any(coverage.get('pause_reason') for coverage in run.get('coverage', {}).values())
    if status == 'partial' or (status == 'completed' and not paused):
        alerts.append({'id': identifier + ':finished', 'kind': kind, 'text': ALERTS[kind][2]})
    elif status == 'failed' and not has_limit:
        alerts.append({'id': identifier + ':finished', 'kind': kind, 'text': 'Research could not be completed.'})
    return alerts


def matching_alerts(store, actor, state):
    """The end of this person's latest matching run, and whether it is still under way. Runs they stopped stay silent."""
    job = store.job if store else None
    ended = job is not None and not job.running
    # A run that ended before this browser session opened is old news.
    earlier = state.setdefault('matching', job.id if ended else '')
    if job is None or job.actor != actor or job.id == earlier:
        return [], False
    text = {'done': ALERTS['matching'][2], 'failed': 'Matching could not be completed.'}.get(job.state)
    return [{'id': job.id + ':matching', 'kind': 'matching', 'text': text}] if text else [], not ended


def deck_alerts(store, actor, state, since):
    """One alert when no deck is left to score, however many there were, and whether any still is."""
    if store is None:
        return [], False
    active, paused, held, completed, failed = store.outcomes(actor)
    seen = state.setdefault('decks', {'since': since, 'paused': paused, 'held': held, 'round': 0, 'alerts': []})
    if active:
        # Decks paused before this work started say nothing about how it ended.
        seen.update(paused=min(seen['paused'], paused), held=min(seen['held'], held))
        return seen['alerts'], True
    latest = max(completed, failed)
    if held > seen['held']:
        text = 'Deck evaluation paused.'
    elif paused > seen['paused']:
        text = ''  # Paused by the user, who knows there is more to score.
    elif completed > seen['since']:
        text = ALERTS['decks'][2]
    else:
        text = 'Deck evaluation could not be completed.' if failed > seen['since'] else ''
    if text:
        seen['round'] += 1
        seen['alerts'] = [{'id': f'{latest}:{seen["round"]}:decks', 'kind': 'decks', 'text': text}]
    seen.update(since=max(seen['since'], latest), paused=paused, held=held)
    return seen['alerts'], False


@st.fragment
def watch(store, actor, *, workspaces=None):
    """Follow research in both workspaces, matching and deck evaluation from any page."""
    since = st.session_state.setdefault('prism:voice_since', now())
    state, url = st.session_state.setdefault('prism:voice_followed', {}), str(store.engine.url)
    matched, matching = matching_alerts(_stores.get(('matching', url)), actor, state)
    scored, scoring = deck_alerts(_stores.get(('decks', url)), actor, state, since)
    runs = _research(store, actor, workspaces, since)
    alerts = [alert for run in runs for alert in messages(run, since)] + matched + scored
    poll = matching or scoring or any(run['status'] in ACTIVE for run in runs)
    if alerts or poll:
        _play_alerts(alerts, key='prism:research_voice', poll=now() if poll else None)


def _research(store, actor, workspaces, since):
    query = select(jobs.c.payload).where(jobs.c.actor == actor,
        or_(jobs.c.status.in_(ACTIVE), jobs.c.updated_at >= since)).order_by(jobs.c.updated_at, jobs.c.id)
    if workspaces is not None:
        if not workspaces:
            return []
        query = query.where(jobs.c.workspace.in_(workspaces))
    with store.engine.connect() as conn:
        return [json.loads(payload) for payload in conn.scalars(query)]


def announce_reply_sync(identifier):
    _play_alerts([{'id': identifier + ':reply_sync', 'kind': 'reply_sync', 'text': ALERTS['reply_sync'][2]}],
                 key='prism:reply_sync_voice')


def _play_alerts(alerts, *, key, poll=None):
    player = st.components.v2.component('prism_research_voice', js=SPEECH_JS + PLAYER_JS)
    player(key=key, height=0, on_poll_change=lambda: None,
           data={'alerts': alerts, 'poll': poll, 'poll_ms': 5000 if cloud_mode() else 2000})


def settings(kinds=tuple(ALERTS)):
    """The switches for the alerts this person can receive. They are kept in the browser and act at once."""
    st.title('Notifications')
    st.caption('Play spoken alerts in this browser when work finishes. Turn off the ones you do not need.')
    controls = st.components.v2.component('prism_research_voice_settings', html=SETTINGS_HTML,
                                          css=SETTINGS_CSS, js=SPEECH_JS + SETTINGS_JS)
    controls(key='prism:research_voice_settings',
             data=[dict(zip(('kind', 'label', 'detail', 'text'), (kind, *ALERTS[kind]))) for kind in kinds])


SPEECH_JS = r'''
const preference = 'prism:local_research_voice';
const memory = window.prismResearchVoice ??= {enabled: false, handled: new Set()};
// The alerts turned off one by one. New kinds of alert start on.
const mutedPreference = 'prism:voice_alerts_off';
const muted = () => {
  try {
    const saved = JSON.parse(localStorage.getItem(mutedPreference) || '[]');
    return Array.isArray(saved) ? saved : [];
  } catch (_) { return memory.muted || []; }
};
const enabled = () => {
  try { return localStorage.getItem(preference) === 'on'; }
  catch (_) { return memory.enabled; }
};
const supported = 'speechSynthesis' in window && 'SpeechSynthesisUtterance' in window;

// Web Speech exposes the voice name and language. Match known female
// English voices and prefer speech that stays on the device.
const femaleVoice = /\b(?:female|zira|jenny|aria|sonia|hazel|susan|catherine|linda|heera|neerja|samantha|karen|moira|tessa|serena)\b/i;
function speak(text, onError = () => {}) {
  const utterance = new SpeechSynthesisUtterance(text);
  const voices = speechSynthesis.getVoices().filter(voice => /^en\b/i.test(voice.lang) && femaleVoice.test(voice.name));
  const voice = voices.find(voice => voice.localService && voice.lang === 'en-SG')
    || voices.find(voice => voice.localService && /\bzira\b/i.test(voice.name))
    || voices.find(voice => voice.localService) || voices[0];
  if (!voice) {
    onError('A female English voice is unavailable in this browser. Check the installed speech voices and try again.');
    return false;
  }
  utterance.voice = voice;
  utterance.lang = voice.lang;
  utterance.onerror = () => onError('Voice playback failed. Check this browser’s sound and speech settings.');
  speechSynthesis.speak(utterance);
  return true;
}
'''

PLAYER_JS = r'''
export default function ({data, parentElement, setTriggerValue}) {
  clearTimeout(parentElement.prismVoiceTimer);
  parentElement.prismVoiceCleanup?.();
  const heardKey = preference + ':played';
  let played = [];
  try {
    const saved = JSON.parse(localStorage.getItem(heardKey) || '[]');
    if (Array.isArray(saved)) played = saved;
  } catch (_) {}
  const play = () => {
    for (const alert of data.alerts) {
      if (memory.handled.has(alert.id)) continue;
      if (enabled() && !muted().includes(alert.kind) && supported && !played.includes(alert.id)) {
        if (!speak(alert.text)) continue;
        played.push(alert.id);
        try { localStorage.setItem(heardKey, JSON.stringify(played.slice(-100))); } catch (_) {}
      }
      memory.handled.add(alert.id);
    }
  };
  play();
  if (supported && data.alerts.some(alert => !memory.handled.has(alert.id))) {
    speechSynthesis.addEventListener('voiceschanged', play);
    parentElement.prismVoiceCleanup = () => speechSynthesis.removeEventListener('voiceschanged', play);
  }
  if (data.poll) {
    parentElement.prismVoiceTimer = setTimeout(() => setTriggerValue('poll', data.poll), data.poll_ms);
  }
  return () => {
    clearTimeout(parentElement.prismVoiceTimer);
    parentElement.prismVoiceCleanup?.();
  };
}
'''

SETTINGS_HTML = '''
<div class="controls">
  <label><input type="checkbox" class="main"> Voice alerts</label>
  <button type="button">Test voice</button>
</div>
<p role="status" hidden></p>
<fieldset><legend>Alerts to play</legend></fieldset>
'''

SETTINGS_CSS = '''
  .controls { display: flex; align-items: center; flex-wrap: wrap; gap: .75rem; }
  label { display: inline-flex; align-items: center; gap: .45rem; cursor: pointer; }
  input { accent-color: var(--st-primary-color); }
  button { cursor: pointer; font: inherit; padding: .35rem .75rem; color: var(--st-text-color);
           background: var(--st-background-color); border: 1px solid var(--st-border-color);
           border-radius: var(--st-button-radius); }
  button:hover { border-color: var(--st-primary-color); }
  button:disabled { opacity: .55; cursor: default; }
  p { margin-top: .5rem; }
  fieldset { display: grid; gap: .75rem; margin: 1.25rem 0 0; padding: 0; border: 0; }
  legend { margin-bottom: .75rem; padding: 0; font-weight: 600; }
  fieldset label { align-items: flex-start; justify-self: start; }
  fieldset input { margin-top: .3em; }
  fieldset small { display: block; font-size: .875em; opacity: .7; }
  fieldset:disabled { opacity: .55; }
  fieldset:disabled label { cursor: default; }
'''

SETTINGS_JS = r'''
export default function ({data, parentElement}) {
  const toggle = parentElement.querySelector('input.main');
  const choices = parentElement.querySelector('fieldset');
  const test = parentElement.querySelector('button');
  const status = parentElement.querySelector('[role=status]');
  const report = text => {
    status.textContent = text;
    status.hidden = !text;
  };
  const preview = () => {
    report('');
    speak('Research complete.', report);
  };
  choices.querySelectorAll('label').forEach(label => label.remove());
  for (const alert of data) {
    const label = document.createElement('label'), box = document.createElement('input');
    const words = document.createElement('span'), detail = document.createElement('small');
    box.type = 'checkbox';
    box.checked = !muted().includes(alert.kind);
    box.setAttribute('aria-label', alert.label);
    detail.textContent = alert.detail;
    words.append(alert.label, detail);
    label.append(box, words);
    choices.append(label);
    box.onchange = () => {
      const off = muted().filter(kind => kind !== alert.kind);
      if (!box.checked) off.push(alert.kind);
      memory.muted = off;
      try { localStorage.setItem(mutedPreference, JSON.stringify(off)); } catch (_) {}
      report('');
      if (box.checked) speak(alert.text, report);
    };
  }
  toggle.checked = enabled();
  choices.disabled = !supported || !toggle.checked;
  toggle.disabled = test.disabled = !supported;
  if (!supported) report('Voice alerts are unavailable in this browser.');
  test.onclick = preview;
  toggle.onchange = () => {
    memory.enabled = toggle.checked;
    choices.disabled = !toggle.checked;
    try { localStorage.setItem(preference, toggle.checked ? 'on' : 'off'); } catch (_) {}
    if (toggle.checked) preview();
    else {
      speechSynthesis.cancel();
      report('');
    }
  };
}
'''
