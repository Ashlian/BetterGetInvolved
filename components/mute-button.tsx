'use client';
import {useEffect, useState} from 'react';
import {Bell, BellOff} from 'lucide-react';
import type {MuteKind, PushPreferences} from '@/lib/api';
import {loadPushPreferences, pushConfig, setMuted, subscribePushPreferences} from '@/lib/push';

const ERROR_MS = 6000;
const WHAT: Record<MuteKind, string> = {club: 'this club', conversation: 'this chat', post: 'this discussion'};

/** Mutes phone notifications from one club, chat, or forum thread. The Inbox still shows everything. */
export function MuteButton({kind, id, className = ''}: {kind: MuteKind; id: string; className?: string}) {
  const [prefs, setPrefs] = useState<PushPreferences | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');

  useEffect(() => {
    let active = true;
    const stop = subscribePushPreferences(next => {if (active) setPrefs(next);});
    void pushConfig().then(config => config.public_key ? loadPushPreferences() : null).then(next => {if (active && next) setPrefs(next);}).catch(() => undefined);
    return () => {active = false; stop();};
  }, []);

  // The error floats over the page, so it goes away on its own.
  useEffect(() => {
    if (!error) return;
    const timer = setTimeout(() => setError(''), ERROR_MS);
    return () => clearTimeout(timer);
  }, [error]);

  if (!prefs) return null;
  const muted = prefs.muted[kind].includes(id);
  // A fixed name with aria-pressed: screen readers say "Mute notifications from this chat, pressed" when muted.
  const label = `Mute notifications from ${WHAT[kind]}`;

  async function toggle() {
    setBusy(true); setError('');
    try {await setMuted(kind, id, !muted);} catch (e) {setError((e as Error).message);} finally {setBusy(false);}
  }

  return <span className="mute-control">
    <button type="button" className={`button button-secondary button-small mute-button ${className}`.trim()} aria-pressed={muted} aria-label={label} title={error || (muted ? `Unmute notifications from ${WHAT[kind]}` : label)} disabled={busy} onClick={() => void toggle()}>
      {muted ? <Bell size={15} aria-hidden="true"/> : <BellOff size={15} aria-hidden="true"/>}<span>{muted ? 'Unmute' : 'Mute'}</span>
    </button>
    {/* Outside the button, so narrow-screen rules that hide its label can't hide the error. */}
    {error && <span className="form-error mute-error" role="alert">{error}</span>}
  </span>;
}
