'use client';
import {useEffect, useRef, useState, type FormEvent} from 'react';
import {Ban, Bookmark, CalendarDays, Camera, Check, ChevronRight, CircleHelp, Globe2, LoaderCircle, Lock, LogOut, MessageSquare, Pencil, ShieldCheck, Trash2, Users, X} from 'lucide-react';
import {api, post, put, cleanName, relativeTime, CAMPUSES, INTERESTS, MAJORS, type ActivityItem, type CampusEvent, type Club, type ClubRef, type ConversationThread, type ProfileEvent, type ProfileSummary, type StudentDetail, type User} from '@/lib/api';
import {ErrorMessage, SubmitButton} from './account';
import UserAvatar from './avatar';
import Dialog from './dialog';
import {ReportForm} from './detail-dialogs';
import {EventRow} from './event-calendar';
import FriendsPanel from './friends';
import {MessageComposer} from './inbox';
import PushSettings from './push-settings';
import {ClubArt} from './visuals';
import {motion, useReducedMotion} from 'motion/react';

export type ProfileTab = 'clubs' | 'friends' | 'events' | 'saved' | 'activity' | 'passport';
const TABS: {id: ProfileTab; label: string}[] = [{id: 'clubs', label: 'My Clubs'}, {id: 'friends', label: 'Friends'}, {id: 'events', label: 'Events'}, {id: 'saved', label: 'Saved'}, {id: 'activity', label: 'Activity'}, {id:'passport',label:'Passport'}];
const YEARS = Array.from({length: 15}, (_, i) => 2020 + i);
const USERNAME = /^(?![.])(?!.*[.]$)[a-z0-9_.]{3,30}$/;

/** "Computer Science · Class of 2028 · Busch", skipping whatever isn't filled in. */
export function profileLine(person: Pick<User, 'major' | 'grad_year' | 'campus'>) {
  return [person.major, person.grad_year && `Class of ${person.grad_year}`, person.campus].filter(Boolean).join(' · ');
}

/** An event that has ended. */
function isPast(event: CampusEvent) {
  const now = Date.now();
  return Date.parse(event.ends_at || event.starts_at) < now;
}

type Props = {
  user: User; managedClubs: Club[]; tab: ProfileTab; onTab: (tab: ProfileTab) => void;
  /** Changes whenever follows or saves change elsewhere, so the summary is refetched. */
  refreshKey: string;
  savedEventIds: string[];
  onUser: (user: User) => void; onOpenClub: (club: Club) => void; onOpenPerson: (who: string) => void; onOpenEvent: (event: CampusEvent) => void;
  onFollow: (club: Club) => Promise<void> | void; onLater: (club: Club) => Promise<void> | void; onSaveEvent: (event: CampusEvent) => Promise<void> | void;
  onManage: () => void; onLogout: () => void; onDeleted: () => void; onExplore: (where: 'discover' | 'events' | 'forums') => void;
};

export function ProfilePage({user, managedClubs, tab, onTab, refreshKey, savedEventIds, onUser, onOpenClub, onOpenPerson, onOpenEvent, onFollow, onLater, onSaveEvent, onManage, onLogout, onDeleted, onExplore}: Props) {
  const [summary, setSummary] = useState<ProfileSummary | null>(null); const [error, setError] = useState(''); const [editing, setEditing] = useState(false);
  const [eventFilter, setEventFilter] = useState<'upcoming' | 'past'>('upcoming');
  const load = useRef(0);
  const [friendsKey, setFriendsKey] = useState(0);
  useEffect(() => {
    const call = ++load.current; setError('');
    api<ProfileSummary>('/profile/summary').then(result => {if (call === load.current) setSummary(result);}).catch(e => {if (call === load.current) setError((e as Error).message);});
  }, [refreshKey, user.id, friendsKey]);
  const line = profileLine(user);
  const stats = summary?.stats;
  const upcoming = summary?.events.filter(e => !isPast(e)) ?? [];
  const past = (summary?.events.filter(isPast) ?? []).reverse();
  const shownEvents = eventFilter === 'upcoming' ? upcoming : past;
  const savedEvents = summary?.events.filter(e => savedEventIds.includes(e.id) && !isPast(e)) ?? [];
  const reducedMotion = useReducedMotion();

  return <div className="profile-page">
    <section className="profile-hero surface" aria-labelledby="profile-name">
      <div className="profile-identity">
        <button className="profile-photo plain-button" onClick={() => setEditing(true)} aria-label="Change profile photo"><UserAvatar name={user.display_name} url={user.avatar_url} size={88}/><span className="profile-photo-badge" aria-hidden="true"><Camera size={14}/></span></button>
        <div className="profile-names">
          <h2 id="profile-name">{user.display_name}</h2>
          <p className="profile-handle">@{user.netid}<span className={`visibility-badge ${user.profile_visibility}`}>{user.profile_visibility === 'students' ? <><Globe2 size={12}/>Visible to students</> : <><Lock size={12}/>Private</>}</span></p>
          {line && <p className="profile-line">{line}</p>}
        </div>
      </div>
      {user.bio ? <p className="profile-bio">{user.bio}</p> : <p className="profile-bio muted">No bio yet. <button className="inline-link" onClick={() => setEditing(true)}>Add one</button></p>}
      {user.interests.length > 0 && <ul className="profile-tags" aria-label="Interests">{user.interests.map(i => <li key={i}>{i}</li>)}</ul>}
      <ul className="profile-stats" aria-label="Your activity" aria-busy={!stats}>
        {[{key: 'friends', label: 'Friends', value: stats?.friends, tab: 'friends' as const, badge: stats?.friend_requests}, {key: 'clubs', label: 'Clubs', value: stats?.clubs, tab: 'clubs' as const}, {key: 'events', label: 'Events going', value: stats?.events_going, tab: 'events' as const}, {key: 'saved', label: 'Saved', value: stats?.saved, tab: 'saved' as const}, {key: 'posts', label: 'Posts', value: stats?.posts, tab: 'activity' as const}].map(s =>
          <li key={s.key}><button className="profile-stat plain-button" onClick={() => onTab(s.tab)} aria-label={'badge' in s && s.badge ? `${s.value ?? 0} ${s.label}, ${s.badge} new ${s.badge === 1 ? 'request' : 'requests'}` : undefined}><strong className="tabular">{s.value ?? '–'}{'badge' in s && !!s.badge && <span className="stat-badge" aria-hidden="true">{s.badge}</span>}</strong><span>{s.label}</span></button></li>)}
      </ul>
      <button className="button button-secondary full-width" onClick={() => setEditing(true)}><Pencil size={16}/>Edit profile</button>
    </section>

    <div className="profile-tabs segmented" role="tablist" aria-label="Profile sections">{TABS.map(t => <button key={t.id} id={`profile-tab-${t.id}`} role="tab" aria-selected={tab === t.id} aria-controls="profile-tabpanel" className={tab === t.id ? 'selected' : ''} onClick={() => onTab(t.id)}>{t.label}</button>)}</div>

    <section id="profile-tabpanel" role="tabpanel" aria-labelledby={`profile-tab-${tab}`} className="profile-panel">
      {tab === 'friends' ? <FriendsPanel embedded onOpenPerson={onOpenPerson} onOpenClub={onOpenClub} onChanged={() => setFriendsKey(k => k + 1)}/>
      : error ? <div className="surface empty-state"><CircleHelp size={28}/><h3>Couldn’t load your profile</h3><p>{error}</p><button className="button button-secondary" onClick={() => {load.current++; setSummary(null); api<ProfileSummary>('/profile/summary').then(setSummary).catch(e => setError((e as Error).message));}}>Try again</button></div>
      : !summary ? <div className="loading-state" role="status"><LoaderCircle className="spin" size={22}/>Loading your profile…</div>
      : tab === 'clubs' ? <>
          {managedClubs.length > 0 && <div className="profile-group"><h3>Clubs you manage</h3><div className="club-rows">{managedClubs.map(club => <ClubRow key={club.id} club={club} note="Owner" onOpen={() => onOpenClub(club)}/>)}</div><button className="text-button" onClick={onManage}>Open club manager<ChevronRight size={16}/></button></div>}
          <div className="profile-group"><h3>Following</h3>{summary.clubs.length ? <div className="club-rows">{summary.clubs.map(club => <ClubRow key={club.id} club={club} note={club.category} onOpen={() => onOpenClub(club)} action={<button className="text-button" onClick={() => void onFollow(club)}>Unfollow</button>}/>)}</div> : <Empty icon={Users} title="You’re not following any clubs yet" text="Follow a club to keep it here and shape your suggestions." action="Find clubs" onAction={() => onExplore('discover')}/>}</div>
        </>
      : tab === 'events' ? <>
          <div className="segmented small-segmented" role="group" aria-label="Which events">{(['upcoming', 'past'] as const).map(f => <button key={f} aria-pressed={eventFilter === f} className={eventFilter === f ? 'selected' : ''} onClick={() => setEventFilter(f)}>{f === 'upcoming' ? 'Upcoming' : 'Past'}<span className="count">{(f === 'upcoming' ? upcoming : past).length}</span></button>)}</div>
          {shownEvents.length ? <div className="event-list surface">{shownEvents.map(event => <ProfileEventRow key={event.id} event={event} saved={savedEventIds.includes(event.id)} onOpen={() => onOpenEvent(event)} onSave={() => void onSaveEvent(event)}/>)}</div>
            : <Empty icon={CalendarDays} title={eventFilter === 'upcoming' ? 'No upcoming events' : 'No past events'} text={eventFilter === 'upcoming' ? 'Events you RSVP to or save show up here.' : 'Events you went to or saved will collect here after they happen.'} action="Browse events" onAction={() => onExplore('events')}/>}
          <p className="fine-print">“Going” means you RSVP’d; the app doesn’t track check-ins, so past events aren’t confirmed attendance.</p>
        </>
      : tab === 'saved' ? <>
          <div className="profile-group"><h3>Clubs to revisit</h3>{summary.later.length ? <div className="club-rows">{summary.later.map(club => <ClubRow key={club.id} club={club} note={club.category} onOpen={() => onOpenClub(club)} action={<button className="text-button" onClick={() => void onLater(club)}><X size={14}/>Remove</button>}/>)}</div> : <Empty icon={Bookmark} title="Nothing saved for later" text="Choose Later or Save on a club to keep it on this list." action="Go to Discover" onAction={() => onExplore('discover')}/>}</div>
          <div className="profile-group"><h3>Saved events</h3>{savedEvents.length ? <div className="event-list surface">{savedEvents.map(event => <EventRow key={event.id} event={event} saved onOpen={() => onOpenEvent(event)} onSave={() => void onSaveEvent(event)}/>)}</div> : <Empty icon={CalendarDays} title="No saved events" text="Save an event and it appears here." action="Browse events" onAction={() => onExplore('events')}/>}</div>
        </>
      : tab === 'passport' ? <ScarletPassport clubs={summary.clubs.length} events={summary.events} savedEventIds={savedEventIds} activity={summary.activity.length} reducedMotion={!!reducedMotion}/>
      : summary.activity.length ? <ul className="activity-list surface">{summary.activity.map(item => <ActivityRow key={`${item.kind}-${item.id}`} item={item}/>)}</ul>
        : <Empty icon={MessageSquare} title="No activity yet" text="Your forum posts and comments show up here." action="Open Social" onAction={() => onExplore('forums')}/>}
    </section>

    <PushSettings user={user}/>
    <AccountSettings user={user} onLogout={onLogout} onDeleted={onDeleted}/>
    {editing && <EditProfileDialog user={user} onClose={() => setEditing(false)} onSaved={next => {onUser(next); setEditing(false);}} onPhoto={onUser}/>}
  </div>;
}

function ScarletPassport({clubs,events,savedEventIds,activity,reducedMotion}:{clubs:number;events:ProfileEvent[];savedEventIds:string[];activity:number;reducedMotion:boolean}){
  const saved=events.filter(event=>savedEventIds.includes(event.id));
  const explored=new Set(saved.map(event=>event.campus).filter(Boolean)).size>=2;
  const stamps=[
    {title:'First club followed',note:'Follow your first campus community.',earned:clubs>0,mark:'01'},
    {title:'First event saved',note:'Keep an event on your list.',earned:saved.length>0,mark:'02'},
    {title:'Campus explorer',note:'Save events across two or more campuses.',earned:explored,mark:'03'},
    {title:'Community voice',note:'Join the conversation with a post or comment.',earned:activity>0,mark:'04'},
  ];
  return <section className="scarlet-passport" aria-labelledby="passport-title"><header><span className="passport-overline">RUTGERS · NEW BRUNSWICK</span><h2 id="passport-title">Scarlet Passport</h2><p>A small record of the communities you’re finding.</p></header><div className="passport-stamps">{stamps.map((stamp,index)=><motion.article key={stamp.title} className={`passport-stamp ${stamp.earned?'earned':''}`} initial={false} animate={stamp.earned&&!reducedMotion?{scale:[.92,1.04,1],rotate:[-3,2,0]}:{scale:1,rotate:0}} transition={{duration:.5,delay:index*.07}}><span className="passport-mark">{stamp.mark}</span><strong>{stamp.title}</strong><p>{stamp.note}</p><small>{stamp.earned?'EARNED':'NOT YET EARNED'}</small></motion.article>)}</div><p className="passport-note">Stamps reflect saved clubs, events, and community activity in your account. The app does not track attendance.</p></section>;
}

export function ClubRow({club, note, onOpen, action}: {club: ClubRef; note: string; onOpen: () => void; action?: React.ReactNode}) {
  return <div className="club-row"><button className="club-row-main plain-button" onClick={onOpen}><ClubArt category={club.category} color={club.color} logo={club.logo_url}/><span className="club-row-text"><strong>{cleanName(club.name)}</strong><small>{note}</small></span><ChevronRight size={18} aria-hidden="true"/></button>{action}</div>;
}

function ProfileEventRow({event, saved, onOpen, onSave}: {event: ProfileEvent; saved: boolean; onOpen: () => void; onSave: () => void}) {
  return <div className="profile-event">{event.rsvp && <span className={`rsvp-badge ${event.rsvp}`}>{event.rsvp === 'going' ? <><Check size={12}/>Going</> : 'Interested'}</span>}<EventRow event={event} saved={saved} onOpen={onOpen} onSave={onSave}/></div>;
}

function ActivityRow({item}: {item: ActivityItem}) {
  return <li><a className="activity-row" href={`/forums/${encodeURIComponent(item.post_id)}`}><span className="activity-icon" aria-hidden="true"><MessageSquare size={16}/></span><span className="activity-copy"><span className="activity-kind">{item.kind === 'post' ? 'You posted in' : 'You commented in'} {cleanName(item.club_name)}</span><strong>{item.title}</strong>{item.excerpt && <span className="activity-excerpt">“{item.excerpt}”</span>}</span><time dateTime={item.created_at}>{relativeTime(item.created_at)}</time></a></li>;
}

function Empty({icon: Icon, title, text, action, onAction}: {icon: typeof Users; title: string; text: string; action: string; onAction: () => void}) {
  return <div className="surface empty-state compact-empty"><span className="empty-symbol"><Icon size={24}/></span><h3>{title}</h3><p>{text}</p><button className="button button-secondary" onClick={onAction}>{action}</button></div>;
}

function AccountSettings({user, onLogout, onDeleted}: {user: User; onLogout: () => void; onDeleted: () => void}) {
  const [deleting, setDeleting] = useState(false); const [confirm, setConfirm] = useState(''); const [error, setError] = useState(''); const [loading, setLoading] = useState(false);
  async function deleteAccount() {setLoading(true); setError(''); try {await api('/auth/me', {method: 'DELETE'}); onDeleted();} catch (e) {setError((e as Error).message); setLoading(false);}}
  return <section className="surface account-settings" aria-labelledby="account-heading">
    <h3 id="account-heading"><ShieldCheck size={18}/>Privacy and account</h3>
    <p>{user.profile_visibility === 'students' ? `Signed-in Rutgers students can open your profile at /u/${user.netid}. They see your name, NetID, photo, major, class year, campus, bio, interests, and recent posts. Only friends see the clubs you follow. Nobody sees your goals or RSVPs.` : 'Your profile is private: other students see only your name, NetID, and any clubs you manage. Friends see your whole profile and the clubs you follow. Change this in Edit profile.'}</p>
    <p className="fine-print">Signed in as {user.email}. Your interests, major, goals, and follows shape suggestions. KnightLyfe is a student project, not an official Rutgers service. <a className="inline-link" href="/privacy">Privacy Policy</a></p>
    <div className="account-actions"><button className="button button-outline" onClick={onLogout}><LogOut size={16}/>Sign out</button><button className="delete-button" onClick={() => setDeleting(true)}><Trash2 size={15}/>Delete my account and data</button></div>
    {deleting && <Dialog title="Delete your account?" onClose={() => setDeleting(false)}><p className="dialog-description">This permanently removes your profile, photo, preferences, follows, saved events, session, messages, and forum posts and comments. Your direct conversations are removed for the other person too. Removing your posts also deletes other people’s replies to those posts. Type DELETE to confirm.</p><label className="form-stack">Confirmation<input value={confirm} onChange={e => setConfirm(e.target.value)} placeholder="DELETE"/></label><ErrorMessage message={error}/><button className="button button-danger full-width" disabled={confirm !== 'DELETE' || loading} onClick={deleteAccount}>Permanently delete account</button></Dialog>}
  </section>;
}

export function EditProfileDialog({user, onClose, onSaved, onPhoto}: {user: User; onClose: () => void; onSaved: (user: User) => void; onPhoto: (user: User) => void}) {
  const reducedMotion = useReducedMotion();
  const [name, setName] = useState(user.display_name); const [username, setUsername] = useState(user.username ?? ''); const [bio, setBio] = useState(user.bio);
  const [major, setMajor] = useState(user.major); const [year, setYear] = useState(user.grad_year ? String(user.grad_year) : ''); const [campus, setCampus] = useState(user.campus);
  const [interests, setInterests] = useState(user.interests); const [goals, setGoals] = useState(user.goals); const [visibility, setVisibility] = useState(user.profile_visibility); const [messages, setMessages] = useState(user.message_access);
  const [photo, setPhoto] = useState(user.avatar_url); const [photoBusy, setPhotoBusy] = useState(false); const [photoError, setPhotoError] = useState('');
  const [loading, setLoading] = useState(false); const [error, setError] = useState('');
  const handle = username.trim().toLowerCase().replace(/^@/, '');
  const usernameError = handle && !USERNAME.test(handle) ? 'Use 3 to 30 letters, numbers, underscores, or periods (not at the start or end).' : '';
  const nameError = name.trim().length < 2 ? 'Enter at least 2 characters.' : '';

  async function uploadPhoto(file: File) {
    setPhotoError('');
    if (!['image/png', 'image/jpeg', 'image/webp'].includes(file.type)) {setPhotoError('Choose a PNG, JPEG, or WebP image.'); return;}
    if (file.size > 1024 * 1024) {setPhotoError('Photos can be at most 1 MB. Try a smaller image.'); return;}
    setPhotoBusy(true);
    try {
      // The raw image is sent; the server checks its bytes, not the file name.
      const response = await fetch('/api/profile/avatar', {method: 'PUT', credentials: 'include', headers: {'Content-Type': file.type}, body: file});
      const body = await response.json().catch(() => ({}));
      if (!response.ok) throw new Error(typeof body.detail === 'string' ? body.detail : `Upload failed (${response.status}). Please try again.`);
      setPhoto((body as User).avatar_url); onPhoto(body as User);
    } catch (e) {setPhotoError((e as Error).message);} finally {setPhotoBusy(false);}
  }
  async function removePhoto() {
    setPhotoBusy(true); setPhotoError('');
    try {const next = await api<User>('/profile/avatar', {method: 'DELETE'}); setPhoto(null); onPhoto(next);} catch (e) {setPhotoError((e as Error).message);} finally {setPhotoBusy(false);}
  }
  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault(); setError('');
    if (nameError) return;
    setLoading(true);
    try {
      onSaved(await put<User>('/profile', {display_name: name.trim(), bio: bio.trim(), major: major.trim(), grad_year: year ? Number(year) : 0, campus, interests, goals, profile_visibility: visibility, message_access: messages, onboarded: true}));
    } catch (e) {setError((e as Error).message);} finally {setLoading(false);}
  }

  return <Dialog title="Edit profile" wide onClose={onClose}>
    <div className="photo-editor">
      <UserAvatar name={name || user.display_name} url={photo} size={72}/>
      <div><label className="button button-outline button-small file-button"><Camera size={15}/>{photo ? 'Change photo' : 'Add photo'}<input type="file" accept="image/png,image/jpeg,image/webp" disabled={photoBusy} onChange={e => {const file = e.target.files?.[0]; e.target.value = ''; if (file) void uploadPhoto(file);}}/></label>{photo && <button className="text-button" type="button" onClick={() => void removePhoto()} disabled={photoBusy}>Remove</button>}
        <p className="fine-print">{photoBusy ? 'Saving photo…' : 'PNG, JPEG, or WebP up to 1 MB. Photos save right away.'}</p><ErrorMessage message={photoError}/></div>
    </div>
    <form className="form-stack" onSubmit={submit} noValidate>
      <div className="form-columns">
        <label>Name<input value={name} onChange={e => setName(e.target.value)} required minLength={2} maxLength={80} aria-invalid={!!nameError} aria-describedby={nameError ? 'name-error' : undefined}/>{nameError && <span className="field-error" id="name-error">{nameError}</span>}</label>
        <label>NetID<input value={user.netid} readOnly aria-describedby="netid-note"/><span className="field-note" id="netid-note">From your ScarletMail address. It’s your profile link and how people find you.</span></label>
      </div>
      <label>Bio<textarea value={bio} onChange={e => setBio(e.target.value)} rows={3} maxLength={300} placeholder="A line or two about you"/><span className="char-count tabular" aria-live="polite">{bio.length}/300</span></label>
      <div className="form-columns three">
        <label>Major<input list="profile-majors" value={major} onChange={e => setMajor(e.target.value)} maxLength={100} placeholder="e.g. Computer Science"/><datalist id="profile-majors">{MAJORS.map(m => <option key={m} value={m}/>)}</datalist></label>
        <label>Class year<select value={year} onChange={e => setYear(e.target.value)}><option value="">Not shown</option>{YEARS.map(y => <option key={y} value={y}>{y}</option>)}</select></label>
        <label>Home campus<select value={campus} onChange={e => setCampus(e.target.value)}><option value="">Not shown</option>{CAMPUSES.map(c => <option key={c}>{c}</option>)}</select></label>
      </div>
      <fieldset><legend>Interests</legend><div className="interest-picker">{INTERESTS.map((interest,index) => <motion.button key={interest} type="button" className={`interest-option ${interests.includes(interest) ? 'chosen' : ''}`} aria-pressed={interests.includes(interest)} whileTap={reducedMotion?undefined:{scale:.94}} animate={reducedMotion?undefined:{scale:interests.includes(interest)?1.035:1}} transition={{type:'spring',stiffness:360,damping:24,delay:index*.008}} onClick={() => setInterests(interests.includes(interest) ? interests.filter(i => i !== interest) : [...interests, interest])}>{interest}{interests.includes(interest) && <Check size={13}/>}</motion.button>)}</div></fieldset>
      <label>Campus goals <span className="label-note">(private, used only for suggestions)</span><textarea value={goals} onChange={e => setGoals(e.target.value)} rows={2} maxLength={1000} placeholder="What are you hoping to find?"/></label>
      <fieldset className="visibility-choice"><legend>Who can see your profile</legend>
        <label className={`choice ${visibility === 'private' ? 'chosen' : ''}`}><input type="radio" name="visibility" checked={visibility === 'private'} onChange={() => setVisibility('private')}/><Lock size={16}/><span><strong>Only friends</strong><small>Others see your name, NetID, and any clubs you manage. Friends see everything below.</small></span></label>
        <label className={`choice ${visibility === 'students' ? 'chosen' : ''}`}><input type="radio" name="visibility" checked={visibility === 'students'} onChange={() => setVisibility('students')}/><Globe2 size={16}/><span><strong>Signed-in Rutgers students</strong><small>Never your goals or RSVPs. Only friends see the clubs you follow.</small></span></label>
      </fieldset>
      <fieldset className="visibility-choice"><legend>Who can message you</legend>
        <label className={`choice ${messages === 'students' ? 'chosen' : ''}`}><input type="radio" name="message-access" checked={messages === 'students'} onChange={() => setMessages('students')}/><MessageSquare size={16}/><span><strong>Signed-in Rutgers students</strong><small>One message each until you reply. You can block anyone.</small></span></label>
        <label className={`choice ${messages === 'none' ? 'chosen' : ''}`}><input type="radio" name="message-access" checked={messages === 'none'} onChange={() => setMessages('none')}/><Ban size={16}/><span><strong>Nobody new</strong><small>Only people you’ve messaged can reply to you. Questions to clubs you manage still arrive.</small></span></label>
      </fieldset>
      <ErrorMessage message={error}/>
      <div className="form-actions dialog-actions"><button className="button button-outline" type="button" onClick={onClose}>Cancel</button><SubmitButton loading={loading}>Save profile</SubmitButton></div>
    </form>
  </Dialog>;
}
