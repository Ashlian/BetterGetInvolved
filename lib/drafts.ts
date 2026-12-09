// Unsent messages, comments and posts, kept in this tab's sessionStorage so a reload (for example
// tapping a notification) doesn't lose them. Drafts belong to one student: they are kept only while
// someone is signed in, and cleared on sign-out or when a different student signs in.

// Storage names keep the app's former name (ClRUb): renaming them would drop students' unsent drafts.
const PREFIX = 'clrub.draft.';
const OWNER = 'clrub.drafts.owner';
let owner: string | null = null;

function storage(): Storage | null {
  try {return typeof sessionStorage === 'undefined' ? null : sessionStorage;} catch {return null;}
}

/** Who is signed in. Call before drafts are read; a different student clears the last one's drafts. */
export function setDraftOwner(userId: string | null) {
  owner = userId;
  if (!userId) return;
  const store = storage();
  try {
    if (store && store.getItem(OWNER) !== userId) {
      clearDrafts();
      store.setItem(OWNER, userId);
    }
  } catch {}
}

const slot = (key: string) => `${PREFIX}${owner}.${key}`;

/** Which saved draft `key` means right now: it changes with the key and with who is signed in. */
export function draftId(key: string | null): string | null {
  return key === null ? null : `${owner ?? ''}|${key}`;
}

export function readDraft(key: string): string {
  const store = storage();
  if (!owner || !store) return '';
  try {return store.getItem(slot(key)) ?? '';} catch {return '';}
}

/** Saves a draft; an empty one is removed. */
export function writeDraft(key: string, value: string) {
  const store = storage();
  if (!owner || !store) return;
  try {
    if (value) store.setItem(slot(key), value);
    else store.removeItem(slot(key));
  } catch {}
}

/** On sign-out and account deletion: forget every draft in this tab. */
export function clearDrafts() {
  const store = storage();
  if (!store) return;
  try {
    const keys: string[] = [];
    for (let i = 0; i < store.length; i++) {
      const key = store.key(i);
      if (key && (key.startsWith(PREFIX) || key === OWNER)) keys.push(key);
    }
    keys.forEach(key => store.removeItem(key));
  } catch {}
}
