export type Club = {
  id: string; name: string; short_name: string; category: string; description: string; mission: string;
  interests: string[]; campus: string; location: string; meeting_schedule: string; beginner_friendly: boolean;
  membership_fee: string; eligibility: string; contact_email: string; website: string; instagram?: string;
  discord?: string; faqs: {question: string; answer: string}[]; source_url: string; updated_at: string;
  verification: 'unclaimed' | 'verified'; color: string; featured: boolean;
  /** True when emails or Discord invites were withheld because the visitor isn't signed in. */
  contacts_hidden?: boolean;
  /** Uploaded by the club's owners; versioned so it can be cached until replaced. */
  logo_url?: string;
};
export type Recommendation = Club & {score: number; explanation: string; reasons?: string[]; /** The student's interests this club links to in the graph. */ tags?: string[]};
/** Discover's "For you" mode: personalized PageRank over the club graph. */
export type ForYou = {clubs: Recommendation[]; method: 'graph' | 'cold_start'; note: string; graph: Record<string, number>};
export type DiscoverMode = 'random' | 'foryou';
/** How the search box read a query: topics from the club knowledge graph plus hard filters. */
export type SearchUnderstanding = {topics: string[]; terms: string[]; campus: string; beginner: boolean; free: boolean};
/** Natural-language club search. Clubs carry score/explanation when the query had something to rank by. */
export type ClubSearchResult = {clubs: (Club | Recommendation)[]; understood: SearchUnderstanding; method: string};
export type CampusEvent = {
  id: string; club_id: string; club_name: string; title: string; description: string; starts_at: string;
  ends_at: string | null; campus: string; location: string; category: string; cost: number | null;
  beginner_friendly: boolean; registration_url: string; accessibility: string; source_url: string;
  updated_at: string; status: 'scheduled' | 'cancelled';
  /** Real Rutgers listing (Scarlet Sync or Student Affairs); no description or end time is guaranteed. */
  live?: boolean; source?: string; image_url?: string | null;
  /** Student Affairs only: description reduced server-side to p/br/a/lists/emphasis (backend/studentaffairs_events.py). */
  description_html?: string;
  /** Student Affairs only: the event's own "More info" link, often an Instagram post. */
  more_info?: {url: string; label: string} | null;
  departments?: string[];
};
export type LiveSource = {id: string; name: string; source_url: string; synced_at: string | null; count: number; error: string | null};
export type LiveStatus = {synced_at: string | null; count: number; error: string | null; source: string; source_url: string; sources?: LiveSource[]};
export type User = {
  id: string; email: string; display_name: string; role: 'student' | 'officer' | 'admin';
  major: string; interests: string[]; goals: string; campus: string; onboarded: boolean;
  /** Clubs this account owns and may edit in the club manager. */
  managed_club_ids?: string[];
  username: string | null; grad_year: number | null; bio: string;
  /** private: only you. students: other signed-in students can open your profile (never your email or goals). */
  profile_visibility: 'private' | 'students';
  /** Who may start a direct message with you. People you wrote to can always answer. */
  message_access: 'students' | 'none';
  avatar_url: string | null;
  /** The NetID part of the ScarletMail address: the profile's public identifier, shown to signed-in students. */
  netid: string;
};
/** Another student's profile, as they chose to share it. */
export type StudentProfile = Pick<User, 'id' | 'netid' | 'display_name' | 'username' | 'major' | 'grad_year' | 'campus' | 'bio' | 'interests' | 'avatar_url'>;
/** Short form used in lists. A private profile shows only the name. */
export type StudentCard = {id: string; netid: string; display_name: string; shared: boolean; username: string | null; avatar_url: string | null};
export type ClubRef = Pick<Club, 'id' | 'name' | 'category' | 'color' | 'logo_url'>;
/** A student's profile dialog. When `shared` is false, only the name and managed clubs are filled in. */
export type Relation = 'none' | 'outgoing' | 'incoming' | 'friends' | 'self';
/** A profile page. When `shared` is false, only the name, NetID, and managed clubs are filled in; `following` is for friends only. */
export type StudentDetail = StudentProfile & {shared: boolean; is_self: boolean; relation: Relation; can_message: boolean; blocked: boolean; friend_count: number | null; managed_clubs: ClubRef[]; following: Club[] | null; posts: {id: string; title: string; club_name: string; created_at: string}[]};
/** A club's managers, for its managers. Pending ones haven't signed in yet. */
export type ClubManagerList = {managers: (StudentCard & {is_you: boolean})[]; pending: {netid: string}[]; removed_self?: boolean};
export type FriendList = {friends: (StudentCard & {since: string})[]; incoming: (StudentCard & {since: string})[]; outgoing: (StudentCard & {since: string})[]};
/** Clubs friends follow, most recent first. */
export type FriendsFollowing = {club: Club; friends: StudentCard[]; latest: string | null; following: boolean}[];
/** Names are only sent to signed-in students; guests get the count. */
export type ClubManagers = {count: number; managers: StudentCard[]; is_manager: boolean; conversation_id: string | null};
export type Unread = {messages: number; notifications: number};
export type PushConfig = {public_key: string | null};
export type PushCategory = 'messages' | 'announcements' | 'events' | 'forums' | 'friends' | 'management';
export type MuteKind = 'club' | 'conversation' | 'post';
export type PushPreferences = {categories: Record<PushCategory, boolean>; muted: Record<MuteKind, string[]>};
export type Conversation = {
  id: string; kind: 'direct' | 'club' | 'group';
  /** Groups only: the chosen name (the title falls back to members' names) and the members. */
  name?: string | null; members?: StudentCard[] | null;
  /** 'club' when you are answering as one of the club's managers. */
  side: 'student' | 'club';
  title: string; person: StudentCard | null; club: ClubRef | null; last_message: string; last_is_mine: boolean; last_message_at: string;
  unread: number; needs_reply: boolean; request: boolean; awaiting_reply: boolean;
};
export type ConversationThread = Conversation & {can_reply: boolean; reply_note: string; blocked_by_me: boolean; messages: {id: string; body: string; created_at: string; mine: boolean; as_club: boolean; author_id: string; author_name: string}[]};
export type Notification = {
  id: string; kind: 'comment' | 'reply' | 'announcement' | 'event_new' | 'event_changed' | 'event_cancelled' | 'event_back' | 'friend_request' | 'friend_accepted' | 'manager_added'; created_at: string; read: boolean;
  actor_id: string | null; actor_name: string | null; club_id: string | null; club_name: string; post_id: string | null; event_id: string | null; title: string; excerpt: string;
};
export type Inbox = {conversations: Conversation[]; notifications: Notification[]; unread: Unread};
export type ProfileEvent = CampusEvent & {rsvp: 'going' | 'interested' | null; saved: boolean};
export type ActivityItem = {kind: 'post' | 'comment'; id: string; post_id: string; title: string; club_id: string; club_name: string; created_at: string; comment_count?: number; excerpt?: string};
/** The signed-in student's own profile page. Counts come straight from their records. */
export type ProfileSummary = {stats: {clubs: number; events_going: number; saved: number; posts: number; friends: number; friend_requests: number}; clubs: Club[]; later: Club[]; events: ProfileEvent[]; activity: ActivityItem[]};
export type AuthConfig = {google_client_id: string | null; allowed_domains: string[]};
export type Saved = {club_ids: string[]; event_ids: string[]; dismissed_ids: string[]; maybe_later_ids?: string[]; rsvps?: Record<string, 'going' | 'interested'>; live_events?: CampusEvent[]};
export type Answer = {answer: string; sources: {title: string; url: string; excerpt: string}[]; supported: boolean; method: string};
export type Analytics = {clubs: {club_id: string; name: string; follows: number; saved_events: number; rsvps: number; events: number}[]; note: string};
export type ForumPost = {
  id: string;
  club_id: string;
  club_name: string;
  title: string;
  body: string;
  author_name: string;
  /** Set only when the author shares their profile with signed-in students. */
  author_username?: string | null;
  /** Present only for signed-in viewers, who can open the author's profile. */
  author_id?: string;
  author_avatar_url?: string | null;
  author_is_manager?: boolean;
  created_at: string;
  updated_at: string;
  comment_count: number;
  can_delete: boolean;
};
export type ForumComment = {
  id: string;
  post_id: string;
  body: string;
  author_name: string;
  author_username?: string | null;
  /** Present only for signed-in viewers, who can open the author's profile. */
  author_id?: string;
  author_avatar_url?: string | null;
  author_is_manager?: boolean;
  created_at: string;
  can_delete: boolean;
};
export type ForumThread = ForumPost & {comments: ForumComment[]};

export async function api<T>(path: string, options?: RequestInit): Promise<T> {
  const response = await fetch(`/api${path}`, {
    credentials: 'include', ...options,
    headers: {'Content-Type': 'application/json', ...options?.headers},
  });
  if (!response.ok) {
    const body = await response.json().catch(() => ({}));
    const detail = typeof body.detail === 'string' ? body.detail : body.detail ? 'Please check the fields and try again.' : `Request failed (${response.status}). Please try again.`;
    throw new Error(detail);
  }
  return response.json();
}
export const post = <T,>(path: string, body?: unknown) => api<T>(path, {method: 'POST', body: body === undefined ? undefined : JSON.stringify(body)});
export const put = <T,>(path: string, body: unknown) => api<T>(path, {method: 'PUT', body: JSON.stringify(body)});
export const cleanName = (name: string) => name.trim();
export const dateFormat = (date: string | Date, options: Intl.DateTimeFormatOptions) => new Intl.DateTimeFormat('en-US', {timeZone: 'America/New_York', ...options}).format(new Date(date));
export const dateKey = (date: string) => dateFormat(date, {year: 'numeric', month: '2-digit', day: '2-digit'});
export const eventTime = (date: string) => dateFormat(date, {hour: 'numeric', minute: '2-digit'});
/** Overlap checks treat an event with no listed end as a one-hour block. */
export const eventEnd = (event: CampusEvent) => event.ends_at ? Date.parse(event.ends_at) : Date.parse(event.starts_at) + 60 * 60 * 1000;
export const overlaps = (a: CampusEvent, b: CampusEvent) => a.status !== 'cancelled' && b.status !== 'cancelled' && Date.parse(a.starts_at) < eventEnd(b) && Date.parse(b.starts_at) < eventEnd(a);
export const timeRange = (event: CampusEvent) => event.ends_at ? `${eventTime(event.starts_at)} – ${eventTime(event.ends_at)}` : `Starts ${eventTime(event.starts_at)}`;
export const costLabel = (event: CampusEvent) => event.cost === 0 ? 'Free' : event.cost === null ? 'Cost not listed' : `$${event.cost.toFixed(2)}`;
export function relativeTime(iso: string) {const minutes = Math.round((Date.now() - Date.parse(iso)) / 60000); return minutes < 2 ? 'just now' : minutes < 60 ? `${minutes} min ago` : minutes < 48 * 60 ? `${Math.round(minutes / 60)} h ago` : dateFormat(iso, {month: 'short', day: 'numeric'});}
export const CAMPUSES = ['College Avenue', 'Busch', 'Livingston', 'Cook', 'Douglass'];
/** Suggestions for the major field; students can type any major. */
export const MAJORS = ['Accounting', 'Biological Sciences', 'Biomedical Engineering', 'Business Analytics and Information Technology', 'Chemical Engineering', 'Chemistry', 'Civil Engineering', 'Cognitive Science', 'Communication', 'Computer Engineering', 'Computer Science', 'Criminal Justice', 'Data Science', 'Economics', 'Electrical Engineering', 'English', 'Environmental Sciences', 'Exercise Science', 'Finance', 'Food Science', 'History', 'Industrial Engineering', 'Information Technology and Informatics', 'Journalism and Media Studies', 'Labor and Employment Relations', 'Management', 'Marine Sciences', 'Marketing', 'Mathematics', 'Mechanical Engineering', 'Nursing', 'Nutritional Sciences', 'Pharmacy', 'Philosophy', 'Physics', 'Planning and Public Policy', 'Political Science', 'Psychology', 'Public Health', 'Sociology', 'Supply Chain Management', 'Visual Arts', 'Undecided'];
export const INTERESTS = ['Technology', 'Arts & Music', 'Volunteering', 'Entrepreneurship', 'Culture', 'Science', 'Outdoors', 'Wellbeing', 'Gaming', 'Professional growth'];
