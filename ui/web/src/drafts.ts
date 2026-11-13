/**
 * A start panel closed before its session started, kept as a draft: what
 * its form held, ready to open again (from the dock at the bottom of the
 * window, or the page's New button), so that fixing a setting elsewhere (a
 * start refused until the companion is paired, say) loses nothing.
 *
 * One draft per kind of panel, in this page's memory only: nothing is
 * written to the browser's storage, and a reload starts over. It goes when
 * the session starts or is scheduled, or when the user cancels the panel or
 * discards the draft.
 */

import { useEffect, useState } from 'react';
import type { StartChips } from './bars';
import type { StartSessionOptions } from './types';

export type DraftKind = 'local' | 'remote';

export interface Draft {
  kind: DraftKind;
  /** The form's options, as `initialOptions` takes them (the chips' items left out). */
  initial: Partial<StartSessionOptions>;
  /** The page bar's chips, with what the form picked. */
  chips?: StartChips;
}

const drafts: Partial<Record<DraftKind, Draft>> = {};
// Panels open now: their draft is on screen, not in the dock.
const open = new Set<DraftKind>();
// A draft to open once its page is shown (the dock's Reopen from another page).
let reopening: DraftKind | null = null;
const listeners = new Set<() => void>();

function changed() {
  listeners.forEach((listener) => listener());
}

export function saveDraft(draft: Draft) {
  drafts[draft.kind] = draft;
  changed();
}

export function getDraft(kind: DraftKind): Draft | undefined {
  return drafts[kind];
}

export function discardDraft(kind: DraftKind) {
  delete drafts[kind];
  changed();
}

/** Whether a start panel of this kind is open: its draft leaves the dock meanwhile. */
export function setPanelOpen(kind: DraftKind, isOpen: boolean) {
  if (isOpen) open.add(kind);
  else open.delete(kind);
  changed();
}

/** The dock's Reopen: shows the draft's page, which opens its panel (useReopen). */
export function reopenDraft(kind: DraftKind) {
  reopening = kind;
  const page = kind === 'remote' ? '#/remote' : '#/sessions';
  if (!window.location.hash.startsWith(page)) window.location.hash = page;
  changed();
}

function useDraftVersion(): number {
  const [version, setVersion] = useState(0);
  useEffect(() => {
    const listener = () => setVersion((v) => v + 1);
    listeners.add(listener);
    return () => { listeners.delete(listener); };
  }, []);
  return version;
}

/** The drafts not on screen, for the dock. */
export function useDockedDrafts(): Draft[] {
  useDraftVersion();
  return (['local', 'remote'] as const).filter((k) => drafts[k] && !open.has(k)).map((k) => drafts[k]!);
}

/** On the draft's page: `onReopen` runs when the dock asks for it, now or once the page is shown. */
export function useReopen(kind: DraftKind, onReopen: (draft: Draft) => void) {
  const version = useDraftVersion();
  useEffect(() => {
    if (reopening !== kind) return;
    reopening = null;
    const draft = drafts[kind];
    if (draft) onReopen(draft);
    // eslint-disable-next-line react-hooks/exhaustive-deps -- on a request only
  }, [version, kind]);
}
