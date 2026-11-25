/**
 * The configuration every page edits, held once for the whole Web UI.
 *
 * One file is edited at a time: the main config (~/.cactus/cactus.yaml) or an
 * organization's, laid over it. It starts as the one new sessions use, and the
 * sidebar's chooser switches it. Each page's Configure tab edits a draft of
 * that file's own mapping, saved with the save bar; the draft lives here, so
 * changes not saved yet survive moving between pages. The context bar at the
 * top of a page saves one key at once instead (`quickSet`), from the file as
 * saved, and the draft follows.
 *
 * The bars' choices are not written anywhere: they are what the next sessions
 * started from this window get (bars.ts turns them into start options), until
 * "Save as default" writes them to the file (quickSet) or Reset drops them.
 */

import { createContext, useCallback, useContext, useEffect, useMemo, useRef, useState, type ReactNode } from 'react';
import * as api from './api';
import { getPath, setPath, type Data } from './configData';
import type { ConfigResponse, OrgList } from './types';

/** A bar's choices, by page, then by item: what differs from the file for the next sessions. */
export type Choices = Record<string, Record<string, string | string[]>>;

export interface ConfigStore {
  orgs: OrgList | null;
  /** The organization whose file is edited; null: the main config. */
  target: string | null;
  config: ConfigResponse | null;
  /** The draft of the file's mapping, and the mapping as saved. */
  data: Data;
  original: Data;
  dirty: boolean;
  saving: boolean;
  error: string | null;
  /** What the last save said (the save bar shows it). */
  saved: string | null;
  setTarget: (org: string | null) => void;
  /** Change the draft. */
  set: (path: string[], value: unknown) => void;
  save: () => Promise<void>;
  /**
   * What holds Save back, by field (null: nothing any more): an entry typed in a field but not added to the
   * draft yet, which a save would otherwise leave out without a word. Save says these instead of saving.
   */
  setBlocker: (key: string, problem: string | null) => void;
  discard: () => void;
  /** Save one change at once, from the file as saved; returns the mapping it replaced, for an undo. */
  quickSet: (change: (data: Data) => Data) => Promise<Data>;
  /** Write a whole mapping back (an undo). */
  restore: (data: Data) => Promise<void>;
  reload: () => Promise<void>;
  reloadOrgs: () => Promise<void>;
  choices: Choices;
  /** A bar's choice (undefined: back to the file's value). */
  choose: (page: string, key: string, value: string | string[] | undefined) => void;
  clearChoices: (page: string) => void;
  /** Mark the organization new sessions use (null: the main config alone). */
  chooseInUse: (org: string | null) => Promise<void>;
}

const Context = createContext<ConfigStore | null>(null);

export function useConfig(): ConfigStore {
  const store = useContext(Context);
  if (!store) throw new Error('useConfig outside ConfigProvider');
  return store;
}

/** True when a key under any of these paths differs between the draft and the file. */
export function changedUnder(store: Pick<ConfigStore, 'data' | 'original'>, paths: string[][]): boolean {
  return paths.some((p) => JSON.stringify(getPath(store.data, p)) !== JSON.stringify(getPath(store.original, p)));
}

export function ConfigProvider({ children }: { children: ReactNode }) {
  const [orgs, setOrgs] = useState<OrgList | null>(null);
  // undefined until the organizations are known: the file to start with is the one in use.
  const [target, setTargetState] = useState<string | null | undefined>(undefined);
  const [config, setConfig] = useState<ConfigResponse | null>(null);
  const [data, setData] = useState<Data>({});
  const [original, setOriginal] = useState<Data>({});
  const [dirty, setDirty] = useState(false);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [saved, setSaved] = useState<string | null>(null);
  const [choices, setChoices] = useState<Choices>({});
  // Read when Save is pressed only: a ref, so that a field reporting its state re-renders nothing.
  const blockers = useRef<Record<string, string>>({});
  const setBlocker = useCallback((key: string, problem: string | null) => {
    if (problem) blockers.current[key] = problem;
    else delete blockers.current[key];
  }, []);

  const choose = useCallback((page: string, key: string, value: string | string[] | undefined) => {
    setChoices((c) => {
      const mine = { ...(c[page] ?? {}) };
      if (value === undefined) delete mine[key];
      else mine[key] = value;
      return { ...c, [page]: mine };
    });
  }, []);
  const clearChoices = useCallback((page: string) => setChoices((c) => ({ ...c, [page]: {} })), []);

  const reloadOrgs = useCallback(async () => {
    try {
      const list = await api.getOrgs();
      setOrgs(list);
      setTargetState((t) => (t === undefined ? list.active : t));
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Failed to list the organizations');
      setTargetState((t) => (t === undefined ? null : t));
    }
  }, []);

  const loaded = useCallback((cfg: ConfigResponse) => {
    setConfig(cfg);
    setData(cfg.file_data);
    setOriginal(cfg.file_data);
    setDirty(false);
  }, []);

  const reload = useCallback(async () => {
    if (target === undefined) return;
    try {
      loaded(await api.getConfig(target));
      setError(null);
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Failed to load configuration');
    }
  }, [target, loaded]);

  useEffect(() => { void reloadOrgs(); }, [reloadOrgs]);

  // Closing or reloading the page with changes not saved asks first.
  useEffect(() => {
    if (!dirty) return;
    const warn = (e: BeforeUnloadEvent) => { e.preventDefault(); };
    window.addEventListener('beforeunload', warn);
    return () => window.removeEventListener('beforeunload', warn);
  }, [dirty]);
  useEffect(() => { void reload(); }, [reload]);

  const setTarget = useCallback((org: string | null) => {
    if (dirty && !window.confirm('Discard the unsaved changes?')) return;
    setSaved(null);
    setError(null);
    setChoices({});  // they were made against the other file
    setTargetState(org);
  }, [dirty]);

  const set = useCallback((path: string[], value: unknown) => {
    setDirty(true);
    setSaved(null);
    setData((d) => setPath(d, path, value));
  }, []);

  const save = useCallback(async () => {
    if (target === undefined) return;
    const blocked = Object.values(blockers.current);
    if (blocked.length) {
      setSaved(null);
      setError(blocked.join(' '));
      return;
    }
    setSaving(true);
    setError(null);
    try {
      const cfg = await api.saveConfig(data, target);
      loaded(cfg);
      setSaved(`Saved to ${cfg.config_path}`);
      void reloadOrgs();
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Failed to save');
    } finally {
      setSaving(false);
    }
  }, [data, target, loaded, reloadOrgs]);

  const discard = useCallback(() => {
    setData(original);
    setDirty(false);
    setSaved(null);
    setError(null);
  }, [original]);

  const quickSet = useCallback(async (change: (d: Data) => Data) => {
    if (target === undefined) throw new Error('The configuration is not loaded yet');
    const before = original;
    const cfg = await api.saveConfig(change(before), target);
    setConfig(cfg);
    setOriginal(cfg.file_data);
    // The draft keeps its own changes, with this one applied too.
    setData((d) => (dirty ? change(d) : cfg.file_data));
    return before;
  }, [original, target, dirty]);

  const restore = useCallback(async (mapping: Data) => {
    if (target === undefined) return;
    const cfg = await api.saveConfig(mapping, target);
    setConfig(cfg);
    setOriginal(cfg.file_data);
    if (!dirty) setData(cfg.file_data);
  }, [target, dirty]);

  const chooseInUse = useCallback(async (org: string | null) => {
    setOrgs(await api.selectOrg(org));
  }, []);

  const value = useMemo<ConfigStore>(() => ({
    orgs, target: target ?? null, config, data, original, dirty, saving, error, saved, choices,
    setTarget, set, save, setBlocker, discard, quickSet, restore, reload, reloadOrgs, chooseInUse, choose, clearChoices,
  }), [orgs, target, config, data, original, dirty, saving, error, saved, choices,
    setTarget, set, save, setBlocker, discard, quickSet, restore, reload, reloadOrgs, chooseInUse, choose, clearChoices]);

  return <Context.Provider value={value}>{children}</Context.Provider>;
}
