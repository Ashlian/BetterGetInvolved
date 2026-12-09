'use client';
import {useEffect, useState} from 'react';
import {Bell, LoaderCircle} from 'lucide-react';
import type {PushCategory, PushPreferences, User} from '@/lib/api';
import {disablePush, enablePush, loadPushPreferences, pushConfig, pushState, setCategory, subscribePushPreferences, type PushState} from '@/lib/push';
import {ErrorMessage} from './account';

const CATEGORIES: {id: PushCategory; label: string}[] = [
  {id: 'messages', label: 'Messages'},
  {id: 'announcements', label: 'Club announcements'},
  {id: 'events', label: 'Events'},
  {id: 'forums', label: 'Forum replies'},
  {id: 'friends', label: 'Friend requests'},
  {id: 'management', label: 'Club management'},
];

const DEVICE_TEXT: Record<PushState, string> = {
  off: 'Get notifications on this device for the things you choose below.',
  on: 'Notifications are on for this device.',
  blocked: 'Notifications are blocked for KnightLyfe. Allow them in your browser or phone settings, then come back.',
  'install-first': 'To get notifications on iPhone, add KnightLyfe to your Home Screen: tap Share, then Add to Home Screen, and open it from there.',
  unsupported: 'This browser can’t show notifications.',
};

const count = (n: number, one: string, many: string) => `${n} ${n === 1 ? one : many}`;

/** Profile card: turn notifications on for this device and choose what they're about. */
export default function PushSettings({user}: {user: User}) {
  const [publicKey, setPublicKey] = useState<string | null>(null);
  const [state, setState] = useState<PushState | null>(null);
  const [prefs, setPrefs] = useState<PushPreferences | null>(null);
  const [busy, setBusy] = useState(false);
  const [saving, setSaving] = useState<PushCategory | null>(null);
  const [error, setError] = useState('');

  useEffect(() => {
    let active = true;
    const stop = subscribePushPreferences(next => {if (active) setPrefs(next);});
    void (async () => {
      try {
        const {public_key} = await pushConfig();
        if (!active || !public_key) return;
        const [nextState, nextPrefs] = await Promise.all([pushState(), loadPushPreferences()]);
        if (!active) return;
        setPublicKey(public_key); setState(nextState); setPrefs(nextPrefs);
      } catch {
        // Without the settings there's nothing useful to show; the rest of Profile still works.
      }
    })();
    return () => {active = false; stop();};
  }, [user.id]);

  if (!publicKey || !state || !prefs) return null;

  async function toggleDevice() {
    setBusy(true); setError('');
    try {
      if (state === 'on') await disablePush();
      else await enablePush(publicKey!, user.id);
    } catch (e) {
      setError((e as Error).message);
    }
    setState(await pushState().catch(() => state));
    setBusy(false);
  }

  async function switchCategory(category: PushCategory, enabled: boolean) {
    setSaving(category); setError('');
    try {await setCategory(category, enabled);} catch (e) {setError((e as Error).message);} finally {setSaving(null);}
  }

  const muted = prefs.muted.club.length + prefs.muted.conversation.length + prefs.muted.post.length;
  return <section className="surface account-settings push-settings" aria-labelledby="push-heading">
    <h3 id="push-heading"><Bell size={18}/>Notifications</h3>
    <p>{DEVICE_TEXT[state]}</p>
    {(state === 'off' || state === 'on') && <div className="account-actions">
      <button className={state === 'on' ? 'button button-outline' : 'button button-primary'} onClick={() => void toggleDevice()} disabled={busy}>
        {busy && <LoaderCircle className="spin" size={16}/>}{state === 'on' ? 'Turn off' : 'Turn on'}
      </button>
    </div>}
    <fieldset className="push-categories">
      <legend>Notify me about</legend>
      <div className="settings-list">{CATEGORIES.map(({id, label}) => <label key={id} className="checkbox-label">
        <span>{label}</span>
        <input type="checkbox" role="switch" checked={prefs.categories[id]} aria-checked={prefs.categories[id]} disabled={saving === id} onChange={e => void switchCategory(id, e.target.checked)}/>
      </label>)}</div>
    </fieldset>
    <p className="fine-print">These choices apply on every device where you’ve turned notifications on.{muted > 0 && ` Muted: ${count(prefs.muted.club.length, 'club', 'clubs')}, ${count(prefs.muted.conversation.length, 'chat', 'chats')}, ${count(prefs.muted.post.length, 'discussion', 'discussions')}. Unmute them from the club, chat, or discussion.`}</p>
    <ErrorMessage message={error}/>
  </section>;
}
