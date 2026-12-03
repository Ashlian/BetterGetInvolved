'use client';
import {useCallback, useEffect, useRef, useState, type FormEvent, type KeyboardEvent} from 'react';
import {ArrowLeft, Ban, Bell, LogOut, PenSquare, UserPlus, Users, CalendarDays, CalendarX2, CheckCheck, Inbox as InboxIcon, LoaderCircle, Megaphone, MessageCircle, MessageSquare, MessagesSquare, Send} from 'lucide-react';
import {api, post, cleanName, dateFormat, relativeTime, type Conversation, type ConversationThread, type StudentCard, type Inbox, type Notification, type Unread} from '@/lib/api';
import {ErrorMessage} from './account';
import {useDraft} from '@/lib/use-draft';
import UserAvatar from './avatar';
import {ReportForm} from './detail-dialogs';
import {MuteButton} from './mute-button';
import {ClubArt} from './visuals';
import '@/app/inbox.css';

export type InboxTab = 'messages' | 'notifications' | 'friends';
export type SocialTab = 'discussions' | InboxTab;
const SOCIAL_TABS = [{id: 'discussions' as const, label: 'Discussions', icon: MessagesSquare}, {id: 'messages' as const, label: 'Messages', icon: MessageCircle}, {id: 'friends' as const, label: 'Friends', icon: Users}, {id: 'notifications' as const, label: 'Notifications', icon: Bell}];

/** The sections of Social: public discussions, then this student's own messages and notifications. */
export function SocialTabs({tab, onTab, unread}: {tab: SocialTab; onTab: (tab: SocialTab) => void; unread: Unread}) {
  return <div className="segmented view-switch social-tabs" role="tablist" aria-label="Social sections">{SOCIAL_TABS.map(({id, label, icon: Icon}) => {
    const count = id === 'messages' || id === 'notifications' ? unread[id] : 0;
    return <button key={id} id={`social-tab-${id}`} role="tab" aria-selected={tab === id} aria-controls="social-panel" className={tab === id ? 'selected' : ''} onClick={() => onTab(id)}><Icon size={16}/>{label}{count > 0 && <span className="unread-badge">{count > 99 ? '99+' : count}<span className="sr-only"> unread</span></span>}</button>;
  })}</div>;
}

const MESSAGE_MAX = 2000;
const THREAD_POLL_MS = 10000;

/** A message box that clears only once the message was accepted. */
export function MessageComposer({label, placeholder, button = 'Send', onSend, autoFocus = false, draftKey = null}: {label: string; placeholder: string; button?: string; onSend: (body: string) => Promise<void>; autoFocus?: boolean; /** Keeps the unsent text through a reload. */ draftKey?: string | null}) {
  const [draft, setDraft] = useDraft(draftKey); const [sending, setSending] = useState(false); const [error, setError] = useState('');
  async function submit(event?: FormEvent) {
    event?.preventDefault();
    const body = draft.trim(); if (!body || sending) return;
    setSending(true); setError('');
    try {await onSend(body); setDraft('');} catch (e) {setError((e as Error).message);} finally {setSending(false);}
  }
  function onKeyDown(event: KeyboardEvent<HTMLTextAreaElement>) {
    // Enter sends and Shift+Enter starts a new line. Enter that confirms an IME suggestion does neither.
    if (event.key !== 'Enter' || event.shiftKey || event.nativeEvent.isComposing) return;
    // Touch keyboards have no Shift+Enter, so Enter stays a new line there and the button sends.
    if (window.matchMedia('(hover: none) and (pointer: coarse)').matches) return;
    event.preventDefault(); void submit();
  }
  return <form className="message-composer" onSubmit={event => void submit(event)}>
    <textarea aria-label={label} placeholder={placeholder} value={draft} onChange={e => setDraft(e.target.value)} rows={2} maxLength={MESSAGE_MAX} autoFocus={autoFocus} onKeyDown={onKeyDown} enterKeyHint="enter"/>
    <ErrorMessage message={error}/>
    <div className="composer-row"><span className="composer-hint">Enter to send · Shift + Enter for a new line</span>{draft.length > MESSAGE_MAX - 300 && <span className="char-count tabular">{draft.length}/{MESSAGE_MAX}</span>}<button className="button button-primary button-small" disabled={sending || !draft.trim()}>{sending ? <LoaderCircle size={15} className="spin"/> : <Send size={15}/>}{sending ? 'Sending…' : button}</button></div>
  </form>;
}

type Props = {
  tab: 'messages' | 'notifications';
  conversationId: string | null; onConversation: (id: string | null) => void;
  unread: Unread; onUnread: (unread: Unread) => void;
  onOpenProfile: (id: string) => void; onOpenClub: (id: string) => void; onOpenEvent: (id: string) => void;
};

export default function InboxPage({tab, conversationId, onConversation, unread, onUnread, onOpenProfile, onOpenClub, onOpenEvent}: Props) {
  const [inbox, setInbox] = useState<Inbox | null>(null); const [error, setError] = useState(''); const [composing, setComposing] = useState(false);
  const request = useRef(0);
  const load = useCallback(async () => {
    const call = ++request.current;
    try {const next = await api<Inbox>('/inbox'); if (call === request.current) {setInbox(next); setError(''); onUnread(next.unread);}}
    catch (e) {if (call === request.current) setError((e as Error).message);}
  }, [onUnread]);
  // Reload when the unread totals change (the app polls them) so the list keeps up.
  useEffect(() => {void load();}, [load, unread.messages, unread.notifications]);

  async function markRead(id?: string) {
    try {
      const next = await post<Unread>('/notifications/read', id ? {id} : {});
      request.current++; // An older list must not bring the unread dots back.
      setInbox(current => current && {...current, unread: next, notifications: current.notifications.map(n => !id || n.id === id ? {...n, read: true} : n)});
      onUnread(next);
    } catch (e) {setError((e as Error).message);}
  }
  function openNotification(item: Notification) {
    if (!item.read) void markRead(item.id);
    if (item.event_id) onOpenEvent(item.event_id);
    else if (item.kind.startsWith('friend_') && item.actor_id) onOpenProfile(item.actor_id);
    else if (item.kind === 'manager_added' && item.club_id) onOpenClub(item.club_id);
  }

  return <div className="inbox-page">
    <div id="social-panel" role="tabpanel" aria-labelledby={`social-tab-${tab}`}>
      {error && <div className="inbox-error"><ErrorMessage message={error}/><button className="text-button" onClick={() => void load()}>Try again</button></div>}
      {!inbox ? !error && <div className="loading-state" role="status"><LoaderCircle className="spin" size={22}/>Loading…</div>
      : tab === 'messages' ? <div className={`inbox-layout ${conversationId || composing ? 'has-thread' : ''}`}>
          <section className="conversation-list surface" aria-label="Conversations">
            <div className="conversation-list-top"><button className="button button-primary button-small" onClick={() => {setComposing(true); onConversation(null);}}><PenSquare size={15}/>New message</button></div>
            {inbox.conversations.length ? <ul>{inbox.conversations.map(item => <li key={item.id}><ConversationRow item={item} selected={item.id === conversationId} onOpen={() => {setComposing(false); onConversation(item.id);}}/></li>)}</ul>
              : <div className="empty-state compact-empty"><span className="empty-symbol"><MessagesSquare size={24}/></span><h3>No messages yet</h3><p>Start one with a NetID, or use “Ask about this club” on any club page.</p></div>}
          </section>
          {composing ? <NewMessage onCancel={() => setComposing(false)} onSent={id => {setComposing(false); onConversation(id); void load();}}/>
            : conversationId ? <Thread key={conversationId} id={conversationId} onOpenConversation={id => {onConversation(id); void load();}} onBack={() => onConversation(null)} onChanged={load} onUnread={onUnread} onOpenProfile={onOpenProfile} onOpenClub={onOpenClub}/>
            : inbox.conversations.length > 0 && <div className="thread-placeholder surface"><InboxIcon size={28}/><p>Choose a conversation.</p></div>}
        </div>
      : inbox.notifications.length ? <>
          <div className="notification-bar"><button className="text-button" disabled={!unread.notifications} onClick={() => void markRead()}><CheckCheck size={16}/>Mark all as read</button></div>
          <ul className="notification-list surface">{inbox.notifications.map(item => <li key={item.id}><NotificationRow item={item} onOpen={() => openNotification(item)}/></li>)}</ul>
        </>
      : <div className="surface empty-state compact-empty"><span className="empty-symbol"><Bell size={24}/></span><h3>No notifications yet</h3><p>Replies to your posts, announcements from clubs you follow, and changes to your events show up here.</p></div>}
    </div>
  </div>;
}

function ConversationRow({item, selected, onOpen}: {item: Conversation; selected: boolean; onOpen: () => void}) {
  const clubName = item.club ? cleanName(item.club.name) : '';
  return <button className={`conversation-row plain-button ${selected ? 'selected' : ''} ${item.unread ? 'unread' : ''}`} onClick={onOpen} aria-current={selected ? 'true' : undefined}>
    {item.kind === 'group' ? <span className="group-avatar" aria-hidden="true"><Users size={20}/></span> : item.kind === 'club' && item.side === 'student' && item.club ? <ClubArt category={item.club.category} color={item.club.color} logo={item.club.logo_url} size="small"/> : <UserAvatar name={item.title} url={item.person?.avatar_url} size={42}/>}
    <span className="conversation-copy">
      <span className="conversation-top"><strong>{cleanName(item.title)}</strong><time dateTime={item.last_message_at}>{relativeTime(item.last_message_at)}</time></span>
      {item.side === 'club' && <span className="conversation-context">Question for {clubName}</span>}
      <span className="conversation-preview">{item.last_is_mine && 'You: '}{item.last_message}</span>
      {(item.request || item.needs_reply) && <span className="conversation-flag">{item.request ? 'Message request' : 'Needs a reply'}</span>}
    </span>
    {item.unread > 0 && <span className="unread-badge"><span className="sr-only">Unread: </span>{item.unread}</span>}
  </button>;
}

function Thread({id, onBack, onChanged, onUnread, onOpenProfile, onOpenClub, onOpenConversation}: {id: string; onOpenConversation: (id: string) => void; onBack: () => void; onChanged: () => Promise<void>; onUnread: (unread: Unread) => void; onOpenProfile: (id: string) => void; onOpenClub: (id: string) => void}) {
  const [thread, setThread] = useState<ConversationThread | null>(null); const [error, setError] = useState(''); const [showMembers, setShowMembers] = useState(false); const [adding, setAdding] = useState(false);
  const end = useRef<HTMLDivElement>(null); const request = useRef(0); const changed = useRef(onChanged); changed.current = onChanged;
  const load = useCallback(async () => {
    const call = ++request.current;
    try {
      const next = await api<ConversationThread>(`/conversations/${encodeURIComponent(id)}`);
      if (call !== request.current) return;
      setThread(next); setError('');
      if (next.unread) {onUnread(await post<Unread>(`/conversations/${encodeURIComponent(id)}/read`)); void changed.current();}
    } catch (e) {if (call === request.current) setError((e as Error).message);}
  }, [id, onUnread]);
  useEffect(() => {
    void load();
    const timer = setInterval(() => {if (document.visibilityState === 'visible') void load();}, THREAD_POLL_MS);
    return () => {clearInterval(timer); request.current++;};
  }, [load]);
  const newest = thread?.messages[thread.messages.length - 1]?.id;
  useEffect(() => {if (newest) end.current?.scrollTo({top: end.current.scrollHeight});}, [newest]);

  async function send(body: string) {
    const next = await post<ConversationThread>(`/conversations/${encodeURIComponent(id)}/messages`, {body});
    request.current++; setThread(next); void changed.current();
  }
  async function unblock() {
    if (!thread?.person) return;
    try {await api(`/users/${encodeURIComponent(thread.person.id)}/block`, {method: 'DELETE'}); await load();} catch (e) {setError((e as Error).message);}
  }
  if (!thread) return <section className="thread surface"><button className="text-button thread-back" onClick={onBack}><ArrowLeft size={16}/>All messages</button>{error ? <ErrorMessage message={error}/> : <div className="loading-state" role="status"><LoaderCircle className="spin" size={22}/>Loading…</div>}</section>;
  const clubName = thread.club ? cleanName(thread.club.name) : '';
  return <section className="thread surface" aria-label={`Conversation with ${cleanName(thread.title)}`}>
    <header className="thread-header">
      <button className="icon-button thread-back" onClick={onBack} aria-label="All messages"><ArrowLeft size={18}/></button>
      {thread.kind === 'group' ? <button className="thread-person plain-button" onClick={() => setShowMembers(open => !open)} aria-expanded={showMembers} aria-label={`${thread.title}: ${thread.members?.length ?? 0} people. Show members`}>
        <span className="group-avatar" aria-hidden="true"><Users size={18}/></span><span><strong>{thread.title}</strong><small>{thread.members?.length ?? 0} people · Members and settings</small></span>
      </button> : <button className="thread-person plain-button" onClick={() => thread.person ? onOpenProfile(thread.person.id) : thread.club && onOpenClub(thread.club.id)} aria-label={thread.person ? `View ${thread.title}’s profile` : `View ${clubName}`}>
        {thread.person ? <UserAvatar name={thread.title} url={thread.person.avatar_url} size={38}/> : thread.club && <ClubArt category={thread.club.category} color={thread.club.color} logo={thread.club.logo_url} size="small"/>}
        <span><strong>{cleanName(thread.title)}</strong><small>{thread.side === 'club' ? `Asking ${clubName} · any manager can reply` : thread.kind === 'club' ? 'Every manager of this club can read and reply' : `@${thread.person?.netid ?? ''} · Direct message`}</small></span>
      </button>}
      {(thread.kind === 'group' || (thread.kind === 'direct' && thread.person && !thread.blocked_by_me)) && <button className="button button-secondary button-small thread-add" onClick={() => thread.kind === 'group' ? setShowMembers(true) : setAdding(open => !open)} aria-expanded={thread.kind === 'direct' ? adding : showMembers}><UserPlus size={15}/><span>Add people</span></button>}
      <MuteButton kind="conversation" id={thread.id} className="thread-add"/>
    </header>
    {thread.kind === 'direct' && thread.person && adding && <StartGroup person={thread.person} onCancel={() => setAdding(false)} onStarted={onOpenConversation}/>}
    {thread.kind === 'group' && showMembers && <GroupSettings thread={thread} onChanged={next => {setThread(next); void changed.current();}} onLeft={() => {void changed.current(); onBack();}} onOpenProfile={onOpenProfile}/>}
    {thread.request && <p className="thread-note">This is their first message to you. They can’t send another until you reply.</p>}
    <div className="thread-messages" ref={end} role="log" aria-live="polite" tabIndex={0} aria-label="Messages">
      {thread.messages.map((message, index) => {
        const own = message.mine; const sameSide = thread.side === 'club' ? message.as_club : own;
        const newDay = index === 0 || dayOf(message.created_at) !== dayOf(thread.messages[index - 1].created_at);
        return <div key={message.id}>
          {newDay && <p className="thread-day">{dayOf(message.created_at)}</p>}
          <div className={`bubble-row ${sameSide ? 'mine' : ''}`}><div className="bubble"><span className="sr-only">{own ? 'You' : message.author_name}: </span>{thread.kind !== 'direct' && !own && <span className="bubble-author">{message.author_name}{message.as_club && ' · Club manager'}</span>}<p>{message.body}</p><time dateTime={message.created_at}>{dateFormat(message.created_at, {hour: 'numeric', minute: '2-digit'})}</time></div></div>
        </div>;
      })}
    </div>
    <ErrorMessage message={error}/>
    {thread.can_reply ? <MessageComposer label="Write a message" placeholder={thread.side === 'club' ? `Reply for ${clubName}` : 'Write a message'} onSend={send} draftKey={`conversation:${thread.id}`}/> : <p className="thread-note"><Ban size={14}/>{thread.reply_note}{thread.blocked_by_me && <button className="inline-link" onClick={() => void unblock()}>Unblock</button>}</p>}
    <ReportForm kind="conversation" id={thread.id}/>
  </section>;
}

const dayOf = (iso: string) => dateFormat(iso, {weekday: 'short', month: 'short', day: 'numeric'});

const NOTICE: Record<Notification['kind'], {icon: typeof Bell; text: (n: Notification) => string}> = {
  comment: {icon: MessageSquare, text: n => `${n.actor_name ?? 'Someone'} commented on your post`},
  reply: {icon: MessagesSquare, text: n => `${n.actor_name ?? 'Someone'} replied in a discussion you joined`},
  announcement: {icon: Megaphone, text: n => `${cleanName(n.club_name)} posted an announcement`},
  event_new: {icon: CalendarDays, text: n => `${cleanName(n.club_name)} added an event`},
  event_changed: {icon: CalendarDays, text: () => 'The time or place changed for an event on your list'},
  event_cancelled: {icon: CalendarX2, text: () => 'An event on your list was cancelled'},
  event_back: {icon: CalendarDays, text: () => 'A cancelled event on your list is back on'},
  friend_request: {icon: UserPlus, text: n => `${n.actor_name ?? 'Someone'} sent you a friend request`},
  friend_accepted: {icon: Users, text: n => `${n.actor_name ?? 'Someone'} accepted your friend request`},
  manager_added: {icon: Users, text: n => `${n.actor_name ?? 'Someone'} made you a manager of ${cleanName(n.club_name)}`},
};

function NotificationRow({item, onOpen}: {item: Notification; onOpen: () => void}) {
  const {icon: Icon, text} = NOTICE[item.kind] ?? {icon: Bell, text: () => 'Update'};
  const content = <><span className="activity-icon" aria-hidden="true"><Icon size={16}/></span><span className="activity-copy"><span className="activity-kind">{!item.read && <span className="sr-only">Unread. </span>}{text(item)}</span>{item.title && <strong>{item.title}</strong>}{item.excerpt && <span className="activity-excerpt">“{item.excerpt}”</span>}</span><time dateTime={item.created_at}>{relativeTime(item.created_at)}</time></>;
  const className = `activity-row notification-row ${item.read ? '' : 'unread'}`;
  // Posts have their own page. keepalive lets the read request finish while the page changes.
  if (item.post_id) return <a className={className} href={`/forums/${encodeURIComponent(item.post_id)}`} onClick={() => {if (!item.read) void fetch('/api/notifications/read', {method: 'POST', credentials: 'include', keepalive: true, headers: {'Content-Type': 'application/json'}, body: JSON.stringify({id: item.id})}).catch(() => undefined);}}>{content}</a>;
  return <button className={`${className} plain-button`} onClick={onOpen}>{content}</button>;
}

/** NetIDs typed into "To": separated by commas, spaces, or semicolons, with or without @. */
function parseNetids(text: string) {
  return [...new Set(text.split(/[\s,;]+/).map(item => item.trim().toLowerCase().replace(/^@/, '').replace(/@.*$/, '')).filter(Boolean))];
}

function NewMessage({onCancel, onSent}: {onCancel: () => void; onSent: (id: string) => void}) {
  const [to, setTo] = useState(''); const [name, setName] = useState('');
  const netids = parseNetids(to);
  async function send(body: string) {
    if (!netids.length) throw new Error('Enter at least one NetID.');
    const thread = netids.length === 1
      ? await post<ConversationThread>('/conversations/direct', {user_id: netids[0], body})
      : await post<ConversationThread>('/conversations/group', {members: netids, name: name.trim() || null, body});
    onSent(thread.id);
  }
  return <section className="thread surface new-message" aria-labelledby="new-message-title">
    <header className="thread-header"><button className="icon-button thread-back" onClick={onCancel} aria-label="All messages"><ArrowLeft size={18}/></button><h2 id="new-message-title">New message</h2></header>
    <label className="field-label" htmlFor="message-to">To</label>
    <input id="message-to" className="text-field" value={to} onChange={e => setTo(e.target.value)} placeholder="NetIDs, like abc123 or abc123, xyz45" autoCapitalize="none" autoComplete="off" spellCheck={false} maxLength={600} autoFocus/>
    <p className="fine-print">{netids.length > 1 ? `A group chat with ${netids.length} people and you. You can add friends and people who have messaged you.` : 'One NetID for a direct message, or several for a group chat.'}</p>
    {netids.length > 1 && <><label className="field-label" htmlFor="group-name">Group name <span className="label-note">(optional)</span></label><input id="group-name" className="text-field" value={name} onChange={e => setName(e.target.value)} maxLength={60} placeholder="Chess crew"/></>}
    <MessageComposer label="Message" placeholder="Write a message" onSend={send} draftKey="new-message"/>
  </section>;
}

function GroupSettings({thread, onChanged, onLeft, onOpenProfile}: {thread: ConversationThread; onChanged: (thread: ConversationThread) => void; onLeft: () => void; onOpenProfile: (id: string) => void}) {
  const [add, setAdd] = useState(''); const [name, setName] = useState(thread.name ?? ''); const [error, setError] = useState(''); const [busy, setBusy] = useState(false); const [leaving, setLeaving] = useState(false);
  const path = `/conversations/${encodeURIComponent(thread.id)}`;
  async function run(task: () => Promise<void>) {setBusy(true); setError(''); try {await task();} catch (e) {setError((e as Error).message);} finally {setBusy(false);}}
  return <div className="group-settings">
    <ul className="people-list">{(thread.members ?? []).map(member => <li key={member.id}><button className="person-row plain-button" onClick={() => onOpenProfile(member.netid)}><UserAvatar name={member.display_name} url={member.avatar_url} size={32}/><span><strong>{member.display_name}</strong><small>@{member.netid}</small></span></button></li>)}</ul>
    <form className="inline-form" onSubmit={event => {event.preventDefault(); const ids = parseNetids(add); if (ids.length) void run(async () => {onChanged(await post<ConversationThread>(`${path}/members`, {members: ids})); setAdd('');});}}>
      <input className="text-field" aria-label="Add people by NetID" placeholder="Add people by NetID" value={add} onChange={e => setAdd(e.target.value)} autoCapitalize="none" spellCheck={false}/><button className="button button-secondary button-small" disabled={busy || !add.trim()}><UserPlus size={15}/>Add</button>
    </form>
    <form className="inline-form" onSubmit={event => {event.preventDefault(); void run(async () => onChanged(await api<ConversationThread>(`${path}/name`, {method: 'PUT', body: JSON.stringify({name: name.trim()})})));}}>
      <input className="text-field" aria-label="Group name" placeholder="Group name" value={name} onChange={e => setName(e.target.value)} maxLength={60}/><button className="button button-secondary button-small" disabled={busy || name.trim() === (thread.name ?? '')}>Rename</button>
    </form>
    <ErrorMessage message={error}/>
    {leaving ? <p className="person-confirm"><span>Leave this group? You’ll stop getting its messages.</span><button className="text-button" disabled={busy} onClick={() => void run(async () => {await post(`${path}/leave`); onLeft();})}>Leave</button><button className="text-button muted" onClick={() => setLeaving(false)}>Cancel</button></p>
      : <button className="text-button muted" onClick={() => setLeaving(true)}><LogOut size={14}/>Leave group</button>}
  </div>;
}

/** Adding people to a direct message starts a new group with everyone; the direct message stays as it is. */
function StartGroup({person, onCancel, onStarted}: {person: StudentCard; onCancel: () => void; onStarted: (id: string) => void}) {
  const [add, setAdd] = useState(''); const [name, setName] = useState(''); const [error, setError] = useState(''); const [busy, setBusy] = useState(false);
  const netids = parseNetids(add).filter(id => id !== person.netid);
  async function start(event: FormEvent) {
    event.preventDefault(); if (!netids.length) return;
    setBusy(true); setError('');
    try {onStarted((await post<ConversationThread>('/conversations/group', {members: [person.netid, ...netids], name: name.trim() || null})).id);}
    catch (e) {setError((e as Error).message);} finally {setBusy(false);}
  }
  return <form className="group-settings" onSubmit={start}>
    <p className="fine-print">This starts a new group chat with {person.display_name.split(' ')[0]} and the people you add. Your direct messages stay as they are. You can add friends and people who have messaged you.</p>
    <div className="inline-form"><input className="text-field" aria-label="Add people by NetID" placeholder="NetIDs, like abc123, xyz45" value={add} onChange={e => setAdd(e.target.value)} autoCapitalize="none" spellCheck={false} autoFocus/></div>
    <div className="inline-form"><input className="text-field" aria-label="Group name (optional)" placeholder="Group name (optional)" value={name} onChange={e => setName(e.target.value)} maxLength={60}/></div>
    <ErrorMessage message={error}/>
    <div className="inline-form"><button className="button button-primary button-small" disabled={busy || !netids.length}><UserPlus size={15}/>{busy ? 'Starting…' : `Start group with ${netids.length + 2} people`}</button><button type="button" className="text-button muted" onClick={onCancel}>Cancel</button></div>
  </form>;
}
