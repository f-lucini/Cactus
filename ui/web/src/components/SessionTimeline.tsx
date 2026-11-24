/**
 * A session's timeline: the chat, the AWS calls, the permission requests and
 * the refusals on one time axis (GET /sessions/{id}/timeline), one lane each,
 * above the same points as a list (the chart's table view). The lane chips,
 * the tool chips (the chat's tool calls) and the search narrow both, so the chart never shows a point
 * the list hides.
 *
 * Every text here came from the agent's side (its chat, the host names it
 * tried, the reasons it gave, the CloudTrail parameters), so it is only ever
 * rendered as text. The status is told by the mark's shape as well as its
 * colour, and the list names it in words.
 */

import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import * as api from '../api';
import type { SessionTimeline as Timeline, TimelineItem } from '../types';
import { Button, colors, formatDate, s } from '../ui';

const LANES: { key: TimelineItem['lane']; label: string }[] = [
  { key: 'chat', label: 'Chat' },
  { key: 'aws', label: 'AWS calls' },
  { key: 'requests', label: 'Requests' },
  { key: 'refused', label: 'Refused' },
];

type Shape = 'circle' | 'square' | 'diamond';
// Neutral for what simply happened, so the answers and the refusals stand out.
const STATUS: Record<string, { label: string; color: string; shape: Shape }> = {
  ok: { label: 'ok', color: colors.muted, shape: 'circle' },
  approved: { label: 'approved', color: colors.primary, shape: 'circle' },
  pending: { label: 'waiting', color: colors.warning, shape: 'square' },
  error: { label: 'error', color: colors.warning, shape: 'square' },
  rejected: { label: 'returned', color: colors.warning, shape: 'square' },
  revoked: { label: 'revoked', color: colors.warning, shape: 'square' },
  given_back: { label: 'given back', color: colors.muted, shape: 'circle' },
  denied: { label: 'denied', color: colors.danger, shape: 'diamond' },
};
const statusOf = (status: string) => STATUS[status] ?? STATUS.ok;
// Drawn last, so a refusal is never hidden under a busy lane.
const DRAW_ORDER: Record<string, number> = { ok: 0, approved: 1, denied: 3 };

const GUTTER = 92;
const LANE_HEIGHT = 34;
const AXIS_HEIGHT = 24;
const PAD_RIGHT = 14;
const MINUTE = 60_000;
const TICK_STEPS = [1, 2, 5, 10, 15, 30, 60, 120, 180, 360, 720, 1440, 2880, 10080].map((m) => m * MINUTE);

export function SessionTimeline({ sessionId }: { sessionId: string }) {
  const [timeline, setTimeline] = useState<Timeline | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);
  const [shown, setShown] = useState<Set<string>>(() => new Set(LANES.map((l) => l.key)));
  const [deniedOnly, setDeniedOnly] = useState(false);
  // The tools turned off, not those on: a tool first used while the timeline is open shows.
  const [hiddenTools, setHiddenTools] = useState<Set<string>>(() => new Set());
  // The chat's messages (yours and the agent's) off, to read its tool calls alone.
  const [hideMessages, setHideMessages] = useState(false);
  const [search, setSearch] = useState('');
  const [selected, setSelected] = useState<TimelineItem | null>(null);
  const [hover, setHover] = useState<{ item: TimelineItem; x: number; y: number } | null>(null);
  const [width, setWidth] = useState(720);
  const box = useRef<HTMLDivElement>(null);
  const rows = useRef(new Map<TimelineItem, HTMLLIElement>());

  const [scanError, setScanError] = useState<string | null>(null);

  const load = useCallback(async () => {
    setLoading(true);
    try {
      setTimeline(await api.getSessionTimeline(sessionId));
      setError(null);
    } catch (e) {
      setError(explain(e instanceof Error ? e.message : ''));
    } finally {
      setLoading(false);
    }
  }, [sessionId]);

  useEffect(() => { load(); }, [load]);
  // A running session keeps adding points, and a scan brings the AWS calls when it ends.
  useEffect(() => {
    if (!timeline?.running && !timeline?.scanning) return;
    const interval = setInterval(load, timeline.scanning ? 10000 : 15000);
    return () => clearInterval(interval);
  }, [timeline?.running, timeline?.scanning, load]);

  // The scan Reports runs, at its default level: the timeline needs its CloudTrail events.
  const scan = async () => {
    setScanError(null);
    try {
      await api.generateReport(sessionId);
      await load();
    } catch (e) {
      setScanError(e instanceof Error ? e.message : 'Failed to start the scan');
    }
  };

  useEffect(() => {
    const el = box.current;
    if (!el) return;
    const observer = new ResizeObserver(([entry]) => setWidth(Math.max(320, entry.contentRect.width)));
    observer.observe(el);
    return () => observer.disconnect();
  }, []);

  const query = search.trim().toLowerCase();
  const items = useMemo(
    () => (timeline?.items ?? []).filter((i) => shown.has(i.lane) && (!deniedOnly || i.status === 'denied')
      && !(i.lane === 'chat' && (i.tool ? hiddenTools.has(i.tool) : hideMessages))
      && (!query || i.title.toLowerCase().includes(query) || i.detail.toLowerCase().includes(query))),
    [timeline, shown, deniedOnly, hiddenTools, hideMessages, query]
  );
  const lanes = LANES.filter((l) => shown.has(l.key));

  // The axis covers the session and anything recorded just outside it (the chat's margin, a late answer).
  const [t0, t1] = useMemo(() => {
    const times = (timeline?.items ?? []).map((i) => Date.parse(i.time)).filter((t) => !isNaN(t));
    const start = Math.min(Date.parse(timeline?.start ?? '') || Infinity, ...times);
    const end = Math.max(Date.parse(timeline?.end ?? '') || -Infinity, ...times);
    if (!isFinite(start) || !isFinite(end)) return [0, MINUTE];
    return end - start < MINUTE ? [start, start + MINUTE] : [start, end];
  }, [timeline]);
  const plotWidth = width - GUTTER - PAD_RIGHT;
  const x = (time: string) => GUTTER + ((Date.parse(time) - t0) / (t1 - t0)) * plotWidth;
  const laneY = (lane: string) => AXIS_HEIGHT + lanes.findIndex((l) => l.key === lane) * LANE_HEIGHT + LANE_HEIGHT / 2;
  const height = AXIS_HEIGHT + lanes.length * LANE_HEIGHT + 4;
  const multiDay = t1 - t0 > 20 * 60 * MINUTE;
  const ticks = useMemo(() => axisTicks(t0, t1, Math.max(2, Math.floor(plotWidth / 110))), [t0, t1, plotWidth]);

  const select = (item: TimelineItem) => {
    setSelected(item);
    rows.current.get(item)?.scrollIntoView({ block: 'nearest', behavior: 'smooth' });
  };
  const toggle = (key: string) => (prev: Set<string>) => {
    const next = new Set(prev);
    if (next.has(key)) next.delete(key); else next.add(key);
    return next;
  };
  const toggleLane = (key: string) => setShown(toggle(key));
  const toggleTool = (tool: string) => setHiddenTools(toggle(tool));

  const all = timeline?.items ?? [];
  const denials = all.filter((i) => i.status === 'denied').length;
  // The tools the agent called in the chat, the busiest first: they filter the chat lane only, so they show with it.
  const messages = all.filter((i) => i.lane === 'chat' && !i.tool).length;
  const tools = useMemo(() => {
    const counts = new Map<string, number>();
    for (const i of timeline?.items ?? []) if (i.lane === 'chat' && i.tool) counts.set(i.tool, (counts.get(i.tool) ?? 0) + 1);
    return [...counts].sort((a, b) => b[1] - a[1] || a[0].localeCompare(b[0]));
  }, [timeline]);
  const drawn = [...items].sort((a, b) => (DRAW_ORDER[a.status] ?? 2) - (DRAW_ORDER[b.status] ?? 2));

  return (
    <div data-testid="session-timeline">
      <div style={{ ...s.row, flexWrap: 'wrap', justifyContent: 'space-between', marginBottom: 10 }}>
        <div style={{ ...s.row, flexWrap: 'wrap', gap: 6 }} role="group" aria-label="Lanes shown">
          {LANES.map((lane) => {
            const count = all.filter((i) => i.lane === lane.key).length;
            const on = shown.has(lane.key);
            return (
              <button key={lane.key} type="button" aria-pressed={on} onClick={() => toggleLane(lane.key)}
                style={{ ...styles.chip, ...(on ? styles.chipOn : {}) }}>
                {lane.label} <span style={{ color: colors.muted }}>{count}</span>
              </button>
            );
          })}
          <label style={{ ...s.checkbox, fontSize: 13, marginLeft: 6 }}>
            <input type="checkbox" checked={deniedOnly} onChange={(e) => setDeniedOnly(e.target.checked)} />
            Denials only ({denials})
          </label>
        </div>
        <Button small onClick={load} disabled={loading}>{loading ? 'Loading…' : 'Refresh'}</Button>
      </div>

      {error && <div style={s.error}>{error}</div>}
      {timeline?.aws && !timeline.cloudtrail_scanned_at && (
        <div style={{ ...styles.notice, ...s.row, flexWrap: 'wrap', justifyContent: 'space-between' }} data-testid="timeline-scan">
          <span style={{ flex: 1, minWidth: 240 }}>
            {timeline.scanning
              ? 'Scanning the session: its AWS calls show here when the scan ends, in a few minutes.'
              : timeline.scan_error
                ? `The last scan failed, so the AWS calls are missing: ${timeline.scan_error}`
              : timeline.running
                ? 'No AWS calls yet: they come from the session\'s scan, which reads CloudTrail. Scan once the session has ended (CloudTrail takes about 5 minutes to deliver its events).'
                : 'No AWS calls yet: this session has not been scanned. The scan reads CloudTrail and writes the activity report; the timeline then shows its AWS calls.'}
            {scanError && <span style={{ display: 'block', color: colors.danger, marginTop: 4 }}>{scanError}</span>}
          </span>
          {!timeline.running && !timeline.scanning && <Button small kind="primary" onClick={scan}>{timeline.scan_error ? 'Scan again' : 'Scan now'}</Button>}
        </div>
      )}
      {timeline?.notes.map((note) => <div key={note} style={{ ...s.muted, marginBottom: 6 }}>{note}</div>)}

      <div ref={box} style={{ position: 'relative', margin: '6px 0 4px' }}>
        <svg width={width} height={height} role="img" style={{ display: 'block' }}
          aria-label={`Timeline: ${items.length} points from ${formatDate(timeline?.start)} to ${formatDate(timeline?.end)}; the list below has them all`}>
          {ticks.map((t) => {
            const tx = GUTTER + ((t - t0) / (t1 - t0)) * plotWidth;
            return (
              <g key={t}>
                <line x1={tx} x2={tx} y1={AXIS_HEIGHT - 4} y2={height - 4} stroke={colors.border} strokeWidth={1} />
                <text x={tx} y={AXIS_HEIGHT - 9} textAnchor="middle" fontSize={11} fill={colors.muted}>{tickLabel(t, multiDay)}</text>
              </g>
            );
          })}
          {lanes.map((lane) => (
            <g key={lane.key}>
              <text x={0} y={laneY(lane.key) + 4} fontSize={12.5} fill={colors.muted}>{lane.label}</text>
              <line x1={GUTTER} x2={width - PAD_RIGHT} y1={laneY(lane.key)} y2={laneY(lane.key)} stroke={colors.borderStrong} strokeWidth={1} />
            </g>
          ))}
          {drawn.map((item, i) => {
            const cx = x(item.time), cy = laneY(item.lane);
            if (isNaN(cx)) return null;
            const status = statusOf(item.status);
            return (
              <g key={i} style={{ cursor: 'pointer' }} onClick={() => select(item)}
                onMouseEnter={() => setHover({ item, x: cx, y: cy })} onMouseLeave={() => setHover(null)}>
                <Mark x={cx} y={cy} shape={status.shape} color={status.color} ring={item === selected} />
                <circle cx={cx} cy={cy} r={10} fill="transparent" />
              </g>
            );
          })}
        </svg>
        {hover && <Tooltip item={hover.item} x={hover.x} y={hover.y} width={width} multiDay={multiDay} />}
      </div>

      <div style={{ ...s.row, flexWrap: 'wrap', gap: 14, fontSize: 12, color: colors.muted, marginBottom: 12 }}>
        {(['ok', 'approved', 'pending', 'denied'] as const).map((key) => (
          <span key={key} style={s.row}>
            <svg width={12} height={12} aria-hidden="true"><Mark x={6} y={6} shape={STATUS[key].shape} color={STATUS[key].color} /></svg>
            {key === 'pending' ? 'waiting, error, returned, revoked' : STATUS[key].label}
          </span>
        ))}
      </div>

      <div style={{ ...s.row, flexWrap: 'wrap', gap: 12, marginBottom: 8 }}>
        <div style={styles.searchBox}>
          <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke={colors.faint} strokeWidth={2} strokeLinecap="round" aria-hidden="true">
            <circle cx="11" cy="11" r="7" /><path d="M20 20l-4-4" />
          </svg>
          <input type="search" value={search} onChange={(e) => setSearch(e.target.value)}
            placeholder="Search the points shown" aria-label="Search the timeline's points" style={styles.searchInput} />
        </div>
        {shown.has('chat') && tools.length > 0 && (
          <div style={{ ...s.row, flexWrap: 'wrap', gap: 6, flex: 1, minWidth: 0 }} role="group" aria-label="Chat shown">
            <span style={{ fontSize: 12.5, fontWeight: 600, color: colors.muted, marginRight: 2 }}>Chat</span>
            <button type="button" aria-pressed={!hideMessages} onClick={() => setHideMessages(!hideMessages)}
              style={{ ...styles.chip, ...(hideMessages ? {} : styles.chipOn) }}>
              Messages <span style={{ color: colors.muted }}>{messages}</span>
            </button>
            <span style={{ fontSize: 12.5, fontWeight: 600, color: colors.muted, margin: '0 2px 0 8px' }}>Tools</span>
            {tools.map(([tool, count]) => {
              const on = !hiddenTools.has(tool);
              return (
                <button key={tool} type="button" aria-pressed={on} onClick={() => toggleTool(tool)}
                  style={{ ...styles.chip, ...(on ? styles.chipOn : {}), maxWidth: 260, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}
                  title={tool}>
                  {tool} <span style={{ color: colors.muted }}>{count}</span>
                </button>
              );
            })}
            {(hideMessages || hiddenTools.size > 0) && (
              <button type="button" onClick={() => { setHideMessages(false); setHiddenTools(new Set()); }} style={styles.link}>Show all</button>
            )}
          </div>
        )}
      </div>

      {timeline && items.length === 0 && <div style={s.empty}>Nothing to show{all.length ? ' with these filters' : ' yet'}.</div>}
      <ol style={styles.list}>
        {items.map((item, i) => {
          const status = statusOf(item.status);
          const open = item === selected;
          return (
            <li key={i} ref={(el) => { if (el) rows.current.set(item, el); else rows.current.delete(item); }}
              style={{ ...styles.item, ...(open ? styles.itemOpen : {}) }}>
              <button type="button" onClick={() => setSelected(open ? null : item)} aria-expanded={open} style={styles.itemButton}>
                <span style={styles.time}>{timeLabel(item.time, multiDay)}</span>
                <span style={styles.lane}>{LANES.find((l) => l.key === item.lane)?.label}</span>
                <span style={{ minWidth: 0, flex: 1 }}>
                  <span style={{ fontWeight: 600 }}><Highlight text={item.title} query={query} /></span>
                  {item.status !== 'ok' && (
                    <span style={{ ...styles.status, color: status.color, borderColor: status.color }}>{status.label}</span>
                  )}
                  {item.detail && <span style={open ? styles.detailOpen : styles.detail}><Highlight text={item.detail} query={query} /></span>}
                </span>
              </button>
            </li>
          );
        })}
      </ol>
    </div>
  );
}

/**
 * What went wrong, said so the user can act on it. "Not found" alone is the
 * reply of a server that has no timeline route: one started before an update.
 */
function explain(message: string): string {
  if (message === 'Not found') {
    return 'The Cactus server was started before the timeline existed: restart it (cactus-ui --stop && cactus-ui), then reload the page.';
  }
  if (/^Session .* not found$/.test(message)) {
    return 'This session left no record to draw: it stopped before it got its credentials.';
  }
  return message || 'Failed to load the timeline';
}

/** The text with the search's matches marked: still only text, split around them. */
function Highlight({ text, query }: { text: string; query: string }) {
  if (!query) return <>{text}</>;
  const lower = text.toLowerCase();
  const parts: React.ReactNode[] = [];
  let at = 0;
  for (let hit = lower.indexOf(query); hit !== -1; hit = lower.indexOf(query, at)) {
    parts.push(text.slice(at, hit), <mark key={hit} style={styles.mark}>{text.slice(hit, hit + query.length)}</mark>);
    at = hit + query.length;
  }
  parts.push(text.slice(at));
  return <>{parts}</>;
}

function Mark({ x, y, shape, color, ring }: { x: number; y: number; shape: Shape; color: string; ring?: boolean }) {
  // A ring of the background (the dialog's) keeps overlapping marks apart; the selected one gets the text colour.
  const stroke = ring ? colors.text : colors.surfaceRaised;
  if (shape === 'circle') return <circle cx={x} cy={y} r={4.5} fill={color} stroke={stroke} strokeWidth={2} />;
  if (shape === 'square') return <rect x={x - 4.5} y={y - 4.5} width={9} height={9} rx={1.5} fill={color} stroke={stroke} strokeWidth={2} />;
  return <rect x={-4.5} y={-4.5} width={9} height={9} rx={1} fill={color} stroke={stroke} strokeWidth={2} transform={`translate(${x} ${y}) rotate(45)`} />;
}

function Tooltip({ item, x, y, width, multiDay }: { item: TimelineItem; x: number; y: number; width: number; multiDay: boolean }) {
  const status = statusOf(item.status);
  const left = Math.min(Math.max(x - 140, 0), width - 280);
  return (
    <div role="tooltip" style={{ ...styles.tooltip, left, top: y + 14 }}>
      <div style={{ color: colors.muted, fontSize: 11.5 }}>
        {timeLabel(item.time, multiDay)} · {LANES.find((l) => l.key === item.lane)?.label}
        {item.status !== 'ok' && <> · <span style={{ color: status.color, fontWeight: 600 }}>{status.label}</span></>}
      </div>
      <div style={{ fontWeight: 600, margin: '2px 0', overflowWrap: 'anywhere' }}>{item.title}</div>
      {item.detail && <div style={{ ...styles.detail, color: colors.muted }}>{item.detail.slice(0, 300)}</div>}
    </div>
  );
}

/** Round local times about `count` apart. */
function axisTicks(t0: number, t1: number, count: number): number[] {
  const step = TICK_STEPS.find((st) => (t1 - t0) / st <= count) ?? TICK_STEPS[TICK_STEPS.length - 1];
  const offset = new Date(t0).getTimezoneOffset() * MINUTE;
  const ticks = [];
  for (let t = Math.ceil((t0 - offset) / step) * step + offset; t <= t1; t += step) ticks.push(t);
  return ticks;
}

function tickLabel(t: number, multiDay: boolean): string {
  const d = new Date(t);
  const time = d.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' });
  return multiDay ? `${d.toLocaleDateString([], { month: 'short', day: 'numeric' })} ${time}` : time;
}

function timeLabel(value: string, multiDay: boolean): string {
  const d = new Date(value);
  if (isNaN(d.getTime())) return value;
  const time = d.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', second: '2-digit' });
  return multiDay ? `${d.toLocaleDateString([], { month: 'short', day: 'numeric' })} ${time}` : time;
}

const styles: Record<string, React.CSSProperties> = {
  notice: { gap: 10, padding: '8px 12px', marginBottom: 10, borderRadius: 8, fontSize: 13, border: `1px solid ${colors.border}`, backgroundColor: colors.primaryBg },
  chip: { fontSize: 12.5, fontWeight: 600, fontFamily: 'inherit', padding: '4px 10px', borderRadius: 14, cursor: 'pointer', border: `1px solid ${colors.border}`, backgroundColor: 'transparent', color: colors.muted },
  chipOn: { border: `1px solid ${colors.primary}`, backgroundColor: colors.primaryBg, color: colors.text },
  link: { fontSize: 12.5, fontFamily: 'inherit', padding: '4px 2px', border: 'none', background: 'none', cursor: 'pointer', color: colors.primary },
  searchBox: { display: 'flex', alignItems: 'center', gap: 8, width: 240, maxWidth: '100%', height: 32, padding: '0 10px', border: `1px solid ${colors.borderStrong}`, borderRadius: 9, backgroundColor: colors.surface },
  searchInput: { flex: 1, minWidth: 0, border: 'none', outline: 'none', background: 'transparent', color: colors.text, fontSize: 13, padding: '6px 0', fontFamily: 'inherit' },
  mark: { backgroundColor: colors.warningBg, color: colors.text, borderRadius: 2, padding: 0 },
  tooltip: { position: 'absolute', width: 280, zIndex: 2, pointerEvents: 'none', padding: '8px 10px', borderRadius: 8, fontSize: 12.5, backgroundColor: colors.surface, border: `1px solid ${colors.borderStrong}`, boxShadow: colors.shadowRaised, color: colors.text },
  list: { listStyle: 'none', margin: 0, padding: 0, maxHeight: '45vh', overflowY: 'auto', borderTop: `1px solid ${colors.border}` },
  item: { borderBottom: `1px solid ${colors.border}` },
  itemOpen: { backgroundColor: colors.primaryBg },
  itemButton: { display: 'flex', gap: 10, alignItems: 'baseline', width: '100%', padding: '7px 6px', border: 'none', background: 'none', textAlign: 'left', cursor: 'pointer', fontFamily: 'inherit', fontSize: 13, color: colors.text },
  time: { ...s.mono, color: colors.muted, flexShrink: 0, minWidth: 64 },
  lane: { fontSize: 11.5, fontWeight: 600, color: colors.muted, flexShrink: 0, width: 72 },
  status: { fontSize: 11, fontWeight: 700, marginLeft: 8, padding: '0 6px', borderRadius: 8, border: '1px solid' },
  detail: { display: '-webkit-box', WebkitLineClamp: 2, WebkitBoxOrient: 'vertical', overflow: 'hidden', whiteSpace: 'pre-wrap', overflowWrap: 'anywhere', color: colors.muted, fontSize: 12.5, marginTop: 2 },
  detailOpen: { display: 'block', whiteSpace: 'pre-wrap', overflowWrap: 'anywhere', color: colors.muted, fontSize: 12.5, marginTop: 2 },
};
