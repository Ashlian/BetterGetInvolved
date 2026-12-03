// Phone and desktop push notifications: the service worker, this device's subscription,
// and the student's notification settings (shared by Profile and the mute buttons).
import {api, put, type MuteKind, type PushCategory, type PushConfig, type PushPreferences} from './api';

export type PushState = 'unsupported' | 'install-first' | 'blocked' | 'off' | 'on';

// Which account turned notifications on in this browser, so a different student never
// inherits them (for example when a session expires instead of signing out).
const OWNER_KEY = 'clrub.push.owner';

/** Registers /sw.js. It only shows notifications; it never caches pages. */
export async function registerServiceWorker(): Promise<ServiceWorkerRegistration | null> {
  if (typeof navigator === 'undefined' || !('serviceWorker' in navigator)) return null;
  try {
    return await navigator.serviceWorker.register('/sw.js', {scope: '/', updateViaCache: 'none'});
  } catch {
    return null;
  }
}

let config: Promise<PushConfig> | null = null;
/** The server's public key, or null when push isn't set up there. Fetched once. */
export function pushConfig(): Promise<PushConfig> {
  config ??= api<PushConfig>('/push/config').catch(error => {config = null; throw error;});
  return config;
}

function isIOS() {
  return /iPad|iPhone|iPod/.test(navigator.userAgent) || (navigator.platform === 'MacIntel' && navigator.maxTouchPoints > 1);
}

function isStandalone() {
  return window.matchMedia('(display-mode: standalone)').matches || (navigator as Navigator & {standalone?: boolean}).standalone === true;
}

function supported() {
  return typeof navigator !== 'undefined' && 'serviceWorker' in navigator && typeof window !== 'undefined' && 'PushManager' in window && typeof Notification !== 'undefined';
}

async function currentSubscription(): Promise<PushSubscription | null> {
  if (!supported()) return null;
  const registration = await navigator.serviceWorker.getRegistration('/');
  return registration ? registration.pushManager.getSubscription() : null;
}

/** What this device can do right now. */
export async function pushState(): Promise<PushState> {
  if (typeof navigator === 'undefined') return 'unsupported';
  // iPhone and iPad only allow push for apps added to the Home Screen.
  if (isIOS() && !isStandalone()) return 'install-first';
  if (!supported()) return 'unsupported';
  if (Notification.permission === 'denied') return 'blocked';
  return (await currentSubscription()) ? 'on' : 'off';
}

function keyBytes(base64url: string) {
  const base64 = (base64url + '='.repeat((4 - (base64url.length % 4)) % 4)).replace(/-/g, '+').replace(/_/g, '/');
  const raw = atob(base64);
  return Uint8Array.from(raw, char => char.charCodeAt(0));
}

function sameKey(a: ArrayBuffer | null | undefined, b: Uint8Array) {
  if (!a) return false;
  const bytes = new Uint8Array(a);
  return bytes.length === b.length && bytes.every((value, i) => value === b[i]);
}

function forgetOwner() {
  try {localStorage.removeItem(OWNER_KEY);} catch {}
}

/** Ask for permission, subscribe this browser, and register it for the signed-in student. */
export async function enablePush(publicKey: string, userId: string): Promise<void> {
  const permission = await Notification.requestPermission();
  if (permission !== 'granted') throw new Error('Notifications weren’t allowed. Allow them for ClRUb in your browser or phone settings, then try again.');
  if (!(await registerServiceWorker())) throw new Error('This browser can’t show notifications.');
  // On a first visit the worker may still be installing; subscribing needs an active one.
  const registration = await navigator.serviceWorker.ready;
  const key = keyBytes(publicKey);
  let subscription = await registration.pushManager.getSubscription();
  if (subscription && !sameKey(subscription.options.applicationServerKey, key)) {
    // Made with an older server key: it can't receive pushes from this one.
    await subscription.unsubscribe();
    subscription = null;
  }
  subscription ??= await registration.pushManager.subscribe({userVisibleOnly: true, applicationServerKey: key});
  try {
    await put('/push/subscription', subscription.toJSON());
  } catch (error) {
    await subscription.unsubscribe().catch(() => false);
    forgetOwner();
    throw error;
  }
  try {localStorage.setItem(OWNER_KEY, userId);} catch {}
}

/** Stop notifications on this device. */
export async function disablePush(): Promise<void> {
  const subscription = await currentSubscription();
  if (!subscription) return;
  await api('/push/subscription', {method: 'DELETE', body: JSON.stringify({endpoint: subscription.endpoint})});
  await subscription.unsubscribe();
  forgetOwner();
}

/** On sign-out and account deletion: drop this browser's subscription. The server removes its copy itself. */
export async function forgetDevicePush(): Promise<void> {
  try {
    const subscription = await currentSubscription();
    await subscription?.unsubscribe();
  } catch {}
  forgetOwner();
}

/** After sign-in: keep this device's notifications only if this student turned them on here. */
export async function syncDevicePush(userId: string): Promise<void> {
  try {
    const subscription = await currentSubscription();
    if (!subscription) return;
    let owner: string | null = null;
    try {owner = localStorage.getItem(OWNER_KEY);} catch {}
    if (owner === userId) await put('/push/subscription', subscription.toJSON());
    else await forgetDevicePush();
  } catch {}
}

let preferences: Promise<PushPreferences> | null = null;
const listeners = new Set<(p: PushPreferences) => void>();

function publish(next: PushPreferences) {
  preferences = Promise.resolve(next);
  listeners.forEach(listener => listener(next));
  return next;
}

/** The signed-in student's categories and mutes. Fetched once, then kept in sync by the setters. */
export function loadPushPreferences(): Promise<PushPreferences> {
  preferences ??= api<PushPreferences>('/push/preferences').catch(error => {preferences = null; throw error;});
  return preferences;
}

/** Forget the cached settings, e.g. when a different student signs in. */
export function clearPushCache() {
  preferences = null;
}

export async function setCategory(category: PushCategory, enabled: boolean): Promise<PushPreferences> {
  return publish(await put<PushPreferences>(`/push/categories/${category}`, {enabled}));
}

export async function setMuted(kind: MuteKind, id: string, muted: boolean): Promise<PushPreferences> {
  return publish(await api<PushPreferences>(`/push/mutes/${kind}/${encodeURIComponent(id)}`, {method: muted ? 'PUT' : 'DELETE'}));
}

export function subscribePushPreferences(listener: (p: PushPreferences) => void): () => void {
  listeners.add(listener);
  return () => {listeners.delete(listener);};
}

/** Show the unread total on the installed app's icon (0 clears it). Does nothing where unsupported. */
export function syncAppBadge(count: number): void {
  if (typeof navigator === 'undefined' || !('setAppBadge' in navigator)) return;
  const request = count > 0 ? navigator.setAppBadge(count) : navigator.clearAppBadge();
  void request.catch(() => undefined);
}
