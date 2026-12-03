import {useCallback, useState} from 'react';
import {draftId, readDraft, writeDraft} from './drafts';

/** Like useState(''), but saved per key for this tab (see lib/drafts.ts). A null key isn't saved. */
export function useDraft(key: string | null): [string, (value: string) => void] {
  const id = draftId(key);
  const [state, setState] = useState(() => ({id, value: key ? readDraft(key) : ''}));
  // Another chat or thread, or sign-in finishing after this rendered: show that draft instead.
  let current = state;
  if (state.id !== id) {
    current = {id, value: key ? readDraft(key) : ''};
    setState(current);
  }
  const set = useCallback((value: string) => {
    setState({id, value});
    if (key) writeDraft(key, value);
  }, [id, key]);
  return [current.value, set];
}
