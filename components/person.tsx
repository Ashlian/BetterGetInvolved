'use client';
import {useCallback, useEffect, useState} from 'react';
import {Ban, Check, CircleHelp, Globe2, LoaderCircle, Lock, MessageSquare, UserCheck, UserMinus, UserPlus, Users, X} from 'lucide-react';
import {api, cleanName, post, put, relativeTime, type Club, type ConversationThread, type StudentDetail} from '@/lib/api';
import {ErrorMessage} from './account';
import UserAvatar from './avatar';
import {ReportForm} from './detail-dialogs';
import {MessageComposer} from './inbox';
import {ClubRow, profileLine} from './profile';

type Props = {
  /** NetID or account id. */
  who: string;
  onOpenClub: (id: string) => void;
  onOpenConversation: (id: string) => void;
  /** Called once the profile loads, with the NetID, so the address bar can show /u/<netid>. */
  onResolved: (netid: string) => void;
  onOwnProfile: () => void;
};

/** Another student's profile, as a full page. A private one shows only what anyone may see. */
export default function PersonPage({who, onOpenClub, onOpenConversation, onResolved, onOwnProfile}: Props) {
  const [person, setPerson] = useState<StudentDetail | null>(null); const [error, setError] = useState(''); const [busy, setBusy] = useState(false); const [actionError, setActionError] = useState('');
  const [composing, setComposing] = useState(false); const [confirm, setConfirm] = useState<'block' | 'unfriend' | null>(null);
  const resolved = useCallback(onResolved, [onResolved]);
  const load = useCallback(async () => {
    try {const next = await api<StudentDetail>(`/users/${encodeURIComponent(who)}`); setPerson(next); setError(''); resolved(next.netid);}
    catch (e) {setError((e as Error).message);}
  }, [who, resolved]);
  useEffect(() => {setPerson(null); void load();}, [load]);
  useEffect(() => {if (person?.is_self) onOwnProfile();}, [person?.is_self, onOwnProfile]);

  async function act(run: () => Promise<unknown>) {
    setBusy(true); setActionError('');
    try {await run(); setConfirm(null); await load();} catch (e) {setActionError((e as Error).message);} finally {setBusy(false);}
  }
  async function send(body: string) {
    if (!person) return;
    onOpenConversation((await post<ConversationThread>('/conversations/direct', {user_id: person.id, body})).id);
  }

  if (error) return <div className="surface empty-state"><CircleHelp size={28}/><h2>{error}</h2><p>Check the NetID and try again.</p></div>;
  if (!person) return <div className="loading-state" role="status"><LoaderCircle className="spin" size={22}/>Loading profile…</div>;
  const first = person.display_name.split(' ')[0];
  const friendButton = {
    none: <button className="button button-primary" disabled={busy} onClick={() => void act(() => put(`/friends/${person.id}`, {}))}><UserPlus size={16}/>Add friend</button>,
    outgoing: <button className="button button-secondary" disabled={busy} onClick={() => void act(() => api(`/friends/${person.id}`, {method: 'DELETE'}))} title="Cancel your request"><Check size={16}/>Requested</button>,
    incoming: <><button className="button button-primary" disabled={busy} onClick={() => void act(() => put(`/friends/${person.id}`, {}))}><UserCheck size={16}/>Accept request</button><button className="button button-secondary" disabled={busy} onClick={() => void act(() => api(`/friends/${person.id}`, {method: 'DELETE'}))}><X size={16}/>Decline</button></>,
    friends: <button className="button button-secondary" disabled={busy} onClick={() => setConfirm('unfriend')}><UserCheck size={16}/>Friends</button>,
    self: null,
  }[person.relation];

  return <div className="profile-page person-page">
    <section className="profile-hero surface" aria-labelledby="person-name">
      <div className="profile-identity">
        <UserAvatar name={person.display_name} url={person.avatar_url} size={88}/>
        <div className="profile-names">
          <h2 id="person-name">{person.display_name}</h2>
          <p className="profile-handle">@{person.netid}<span className={`visibility-badge ${person.shared ? 'students' : 'private'}`}>{person.shared ? (person.relation === 'friends' ? <><Users size={12}/>Friend</> : <><Globe2 size={12}/>Shared profile</>) : <><Lock size={12}/>Private profile</>}</span></p>
          {profileLine(person) && <p className="profile-line">{profileLine(person)}</p>}
        </div>
      </div>
      {person.shared ? <>{person.bio && <p className="profile-bio">{person.bio}</p>}{person.interests.length > 0 && <ul className="profile-tags" aria-label="Interests">{person.interests.map(i => <li key={i}>{i}</li>)}</ul>}</>
        : <p className="private-note"><Lock size={14}/>{first} keeps their profile private. Become friends to see it.</p>}
      {person.friend_count !== null && <p className="person-counts"><strong className="tabular">{person.friend_count}</strong> {person.friend_count === 1 ? 'friend' : 'friends'}{person.following && <> · <strong className="tabular">{person.following.length}</strong> {person.following.length === 1 ? 'club' : 'clubs'}</>}</p>}
      {!person.blocked && <div className="person-actions">
        {friendButton}
        {person.can_message && !composing && <button className="button button-secondary" onClick={() => setComposing(true)}><MessageSquare size={16}/>Message</button>}
      </div>}
      {confirm === 'unfriend' && <div className="person-confirm"><span>Remove {first} as a friend? They won’t be told.</span><button className="text-button" disabled={busy} onClick={() => void act(() => api(`/friends/${person.id}`, {method: 'DELETE'}))}><UserMinus size={15}/>Remove friend</button><button className="text-button muted" onClick={() => setConfirm(null)}>Cancel</button></div>}
      {composing && <><MessageComposer label={`Message ${person.display_name}`} placeholder={`Message ${first}`} onSend={send} autoFocus draftKey={`message-to:${person.id}`}/>{person.relation !== 'friends' && <p className="fine-print">You can send one message until they reply.</p>}</>}
      {!person.can_message && !person.blocked && <p className="fine-print">{first} isn’t accepting messages from new people. Friends can always message each other.</p>}
      {person.blocked && <p className="private-note">You blocked {first}. <button className="inline-link" disabled={busy} onClick={() => void act(() => api(`/users/${person.id}/block`, {method: 'DELETE'}))}>Unblock</button></p>}
      <ErrorMessage message={actionError}/>
    </section>

    {person.managed_clubs.length > 0 && <section className="profile-group"><h3>Manages</h3><div className="club-rows">{person.managed_clubs.map(club => <ClubRow key={club.id} club={club} note="Club manager" onOpen={() => onOpenClub(club.id)}/>)}</div></section>}
    <section className="profile-group"><h3>Following</h3>
      {person.following === null ? <p className="empty-line surface">Only {first}’s friends can see the clubs they follow.</p>
        : person.following.length ? <div className="club-rows">{person.following.map((club: Club) => <ClubRow key={club.id} club={club} note={club.category} onOpen={() => onOpenClub(club.id)}/>)}</div>
        : <p className="empty-line surface">{first} isn’t following any clubs yet.</p>}
    </section>
    {person.posts.length > 0 && <section className="profile-group"><h3>Recent posts</h3><ul className="mini-posts surface">{person.posts.map(item => <li key={item.id}><a href={`/forums/${encodeURIComponent(item.id)}`}><strong>{item.title}</strong><small>{cleanName(item.club_name)} · {relativeTime(item.created_at)}</small></a></li>)}</ul></section>}

    <div className="profile-safety">
      {!person.blocked && (confirm === 'block' ? <><span>Block {first}? You won’t be able to message or friend each other.</span><button className="text-button" disabled={busy} onClick={() => void act(() => api(`/users/${person.id}/block`, {method: 'PUT'}))}>Block</button><button className="text-button muted" onClick={() => setConfirm(null)}>Cancel</button></> : <button className="text-button muted" onClick={() => setConfirm('block')}><Ban size={13}/>Block</button>)}
      <ReportForm kind="profile" id={person.id}/>
    </div>
  </div>;
}
