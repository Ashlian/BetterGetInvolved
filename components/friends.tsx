'use client';
import {useCallback, useEffect, useState, type FormEvent} from 'react';
import {Check, Heart, LoaderCircle, UserPlus, Users, X} from 'lucide-react';
import {api, cleanName, put, relativeTime, type Club, type FriendList, type FriendsFollowing, type StudentCard} from '@/lib/api';
import {ErrorMessage} from './account';
import UserAvatar from './avatar';
import {ClubArt} from './visuals';

/** Friends: requests, friends, adding by NetID, and the clubs friends follow. Shown in Community → Friends,
 *  and `embedded` in Profile → Friends. `onChanged` runs after a request is sent, accepted, declined or cancelled. */
export default function FriendsPanel({onOpenPerson, onOpenClub, embedded = false, onChanged}: {onOpenPerson: (who: string) => void; onOpenClub: (club: Club) => void; embedded?: boolean; onChanged?: () => void}) {
  const [list, setList] = useState<FriendList | null>(null); const [feed, setFeed] = useState<FriendsFollowing | null>(null); const [error, setError] = useState('');
  const [netid, setNetid] = useState(''); const [adding, setAdding] = useState(false); const [addError, setAddError] = useState(''); const [added, setAdded] = useState('');
  const load = useCallback(async () => {
    try {const [nextList, nextFeed] = await Promise.all([api<FriendList>('/friends'), api<FriendsFollowing>('/friends/following')]); setList(nextList); setFeed(nextFeed); setError('');}
    catch (e) {setError((e as Error).message);}
  }, []);
  useEffect(() => {void load();}, [load]);

  async function add(event: FormEvent) {
    event.preventDefault();
    const id = netid.trim().toLowerCase().replace(/^@/, ''); if (!id) return;
    setAdding(true); setAddError(''); setAdded('');
    try {const result = await put<{relation: string}>(`/friends/${encodeURIComponent(id)}`, {}); setAdded(result.relation === 'friends' ? `You and ${id} are now friends.` : `Request sent to ${id}.`); setNetid(''); await load(); onChanged?.();}
    catch (e) {setAddError((e as Error).message);} finally {setAdding(false);}
  }
  async function respond(person: StudentCard, accept: boolean) {
    try {if (accept) await put(`/friends/${person.id}`, {}); else await api(`/friends/${person.id}`, {method: 'DELETE'}); await load(); onChanged?.();}
    catch (e) {setError((e as Error).message);}
  }

  return <div {...(embedded ? {} : {id: 'social-panel', role: 'tabpanel', 'aria-labelledby': 'social-tab-friends'})} className={`friends-page${embedded ? ' friends-embedded' : ''}`}>
    <div className="friends-main">
      <form className="friend-add surface" onSubmit={add}>
        <label htmlFor="friend-netid"><UserPlus size={17}/>Add a friend by NetID</label>
        <div className="friend-add-row"><span className="prefixed-input"><span aria-hidden="true">@</span><input id="friend-netid" value={netid} onChange={e => setNetid(e.target.value)} placeholder="abc123" autoCapitalize="none" autoComplete="off" spellCheck={false} maxLength={31}/></span><button className="button button-primary button-small" disabled={adding || !netid.trim()}>{adding ? 'Sending…' : 'Send request'}</button></div>
        <ErrorMessage message={addError}/>{added && <p className="success-message" role="status">{added}</p>}
        <p className="fine-print">Friends see each other’s profile, even a private one, and the clubs each other follows. They can always message each other.</p>
      </form>
      <ErrorMessage message={error}/>
      {!list ? !error && <div className="loading-state" role="status"><LoaderCircle className="spin" size={22}/>Loading…</div> : <>
        {list.incoming.length > 0 && <section className="profile-group"><h3>Friend requests<span className="count">{list.incoming.length}</span></h3><ul className="people-list surface">{list.incoming.map(person => <li key={person.id}><PersonRow person={person} note={`Asked ${relativeTime(person.since)}`} onOpen={() => onOpenPerson(person.netid)}/><div className="people-actions"><button className="button button-primary button-small" onClick={() => void respond(person, true)}><Check size={15}/>Accept</button><button className="icon-button" aria-label={`Decline ${person.display_name}`} onClick={() => void respond(person, false)}><X size={16}/></button></div></li>)}</ul></section>}
        <section className="profile-group"><h3>Friends<span className="count">{list.friends.length}</span></h3>
          {list.friends.length ? <ul className="people-list surface">{list.friends.map(person => <li key={person.id}><PersonRow person={person} onOpen={() => onOpenPerson(person.netid)}/></li>)}</ul>
            : <p className="empty-line surface">No friends yet. Add someone by their NetID, or from their profile.</p>}
        </section>
        {list.outgoing.length > 0 && <section className="profile-group"><h3>Sent requests</h3><ul className="people-list surface">{list.outgoing.map(person => <li key={person.id}><PersonRow person={person} note="Waiting for a reply" onOpen={() => onOpenPerson(person.netid)}/><div className="people-actions"><button className="text-button muted" onClick={() => void respond(person, false)}>Cancel</button></div></li>)}</ul></section>}
      </>}
    </div>
    <aside className="friends-feed">
      <h3><Heart size={16}/>What your friends follow</h3>
      {!feed ? <div className="loading-state" role="status"><LoaderCircle className="spin" size={18}/>Loading…</div>
        : feed.length ? <ul className="people-list surface">{feed.map(item => <li key={item.club.id}><button className="feed-row plain-button" onClick={() => onOpenClub(item.club)}>
            <ClubArt category={item.club.category} color={item.club.color} logo={item.club.logo_url} size="small"/>
            <span className="feed-copy"><strong>{cleanName(item.club.name)}</strong><small>{followedBy(item.friends)}{item.latest ? ` · ${relativeTime(item.latest)}` : ''}</small></span>
            <span className="avatar-stack" aria-hidden="true">{item.friends.slice(0, 3).map(friend => <UserAvatar key={friend.id} name={friend.display_name} url={friend.avatar_url} size={26}/>)}</span>
            {item.following && <span className="feed-mine" title="You follow this club"><Check size={14}/></span>}
          </button></li>)}</ul>
        : <p className="empty-line surface"><Users size={15}/> When your friends follow clubs, they show up here.</p>}
    </aside>
  </div>;
}

function followedBy(friends: StudentCard[]) {
  const names = friends.map(friend => friend.display_name.split(' ')[0]);
  return names.length === 1 ? `${names[0]} follows` : names.length === 2 ? `${names[0]} and ${names[1]} follow` : `${names[0]} and ${names.length - 1} other friends follow`;
}

function PersonRow({person, note, onOpen}: {person: StudentCard; note?: string; onOpen: () => void}) {
  return <button className="person-row plain-button" onClick={onOpen}><UserAvatar name={person.display_name} url={person.avatar_url} size={40}/><span><strong>{person.display_name}</strong><small>@{person.netid}{note ? ` · ${note}` : ''}</small></span></button>;
}
