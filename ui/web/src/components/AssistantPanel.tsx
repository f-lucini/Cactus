/**
 * The help assistant: a button at the bottom of the sidebar that opens a small
 * chat about Cactus (api/routes/assistant.py).
 *
 * The answers come from the documentation only, on the analyses' cheapest
 * model; each one lists the pages it drew on, linked to the Documentation
 * page. The conversation lives in this component (and is lost on reload): the
 * server keeps nothing, and the last turns are sent back with each question.
 * Off with `assistant: false` (Settings › Advanced): the button is then not shown,
 * as soon as the settings are saved. The panel is rendered on <body>, above
 * the page's own sticky elements (the documentation's contents).
 */

import { useEffect, useRef, useState, type CSSProperties } from 'react';
import { createPortal } from 'react-dom';
import * as api from '../api';
import type { AssistantSource, AssistantStatus, AssistantTurn } from '../types';
import { Button, colors, s } from '../ui';
import { Markdown } from './Markdown';

// The user's words and the answers are kept in fields of their own: a question is always shown as typed,
// never through the Markdown renderer (no link in it is made clickable), whatever the rendering code does.
type Message =
  | { role: 'user'; question: string }
  | { role: 'assistant'; text: string; sources?: AssistantSource[]; error?: boolean };

function turn(m: Message): AssistantTurn {
  return m.role === 'user' ? { role: 'user', text: m.question } : { role: 'assistant', text: m.text };
}

const INTRO = 'Ask me how to use Cactus: starting sessions, settings, permissions, reports, budgets, '
  + 'troubleshooting. I answer from the documentation only, and link the pages I used.';

export function AssistantButton() {
  const [status, setStatus] = useState<AssistantStatus | null>(null);
  const [open, setOpen] = useState(false);

  // Read again whenever the settings are saved: turning it off or on there shows at once.
  useEffect(() => {
    const read = () => { api.getAssistant().then(setStatus).catch(() => setStatus(null)); };
    read();
    window.addEventListener(api.CONFIG_SAVED, read);
    return () => window.removeEventListener(api.CONFIG_SAVED, read);
  }, []);

  if (!status?.enabled) return null;
  return (
    <>
      <button type="button" aria-expanded={open}
        onClick={() => setOpen(!open)} style={{ ...styles.fab, ...(open ? styles.fabOpen : {}) }}>
        <IconBot />
        Ask the assistant
      </button>
      {open && createPortal(<AssistantPanel model={status.model} onClose={() => setOpen(false)} />, document.body)}
    </>
  );
}

function AssistantPanel({ model, onClose }: { model: string; onClose: () => void }) {
  const [messages, setMessages] = useState<Message[]>([]);
  const [question, setQuestion] = useState('');
  const [busy, setBusy] = useState(false);
  const bottom = useRef<HTMLDivElement>(null);

  useEffect(() => {
    bottom.current?.scrollIntoView({ block: 'end' });
  }, [messages, busy]);

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => { if (e.key === 'Escape') onClose(); };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [onClose]);

  const send = async () => {
    const text = question.trim();
    if (!text || busy) return;
    const history = messages.filter((m) => m.role === 'user' || !m.error).map(turn);
    setMessages([...messages, { role: 'user', question: text }]);
    setQuestion('');
    setBusy(true);
    try {
      const answer = await api.askAssistant(text, history);
      setMessages((m) => [...m, { role: 'assistant', text: answer.answer, sources: answer.sources }]);
    } catch (e) {
      setMessages((m) => [...m, { role: 'assistant', text: (e as Error).message, error: true }]);
    } finally {
      setBusy(false);
    }
  };

  return (
    <div role="dialog" aria-label="Cactus assistant" style={styles.panel}>
      <div style={{ ...s.row, justifyContent: 'space-between', padding: '10px 12px', borderBottom: `1px solid ${colors.border}` }}>
        <div style={{ minWidth: 0 }}>
          <strong>Cactus assistant</strong>
          <div style={{ fontSize: 11, color: colors.faint }}>{model}</div>
        </div>
        <div style={s.row}>
          {messages.length > 0 && <Button kind="link" small onClick={() => setMessages([])} disabled={busy}>Clear</Button>}
          <Button kind="link" small onClick={onClose} aria-label="Close">✕</Button>
        </div>
      </div>

      <div style={styles.log}>
        <div style={{ ...styles.bubble, ...styles.bot, color: colors.muted }}>{INTRO}</div>
        {messages.map((m, i) => (
          <div key={i} style={{ ...styles.bubble, ...(m.role === 'user' ? styles.user : m.error ? styles.failed : styles.bot) }}>
            {m.role === 'user'
              ? <span style={{ whiteSpace: 'pre-wrap' }}>{m.question}</span>
              : m.error ? <span style={{ whiteSpace: 'pre-wrap' }}>{m.text}</span> : <Markdown text={m.text} />}
            {m.role === 'assistant' && m.sources && m.sources.length > 0 && (
              <div style={{ marginTop: 6, fontSize: 12 }}>
                <span style={{ color: colors.faint }}>Sources: </span>
                {m.sources.map((src, j) => (
                  <span key={j}>
                    {j > 0 && ' · '}
                    <a href={`#/docs/${src.page}${src.anchor ? '#' + src.anchor : ''}`} style={{ color: colors.primary }}>
                      {src.heading ? `${src.title}: ${src.heading}` : src.title}
                    </a>
                  </span>
                ))}
              </div>
            )}
          </div>
        ))}
        {busy && <div style={{ ...styles.bubble, ...styles.bot, color: colors.muted }}>Thinking… (the first question may build the analysis sandbox image)</div>}
        <div ref={bottom} />
      </div>

      <div style={{ padding: 10, borderTop: `1px solid ${colors.border}` }}>
        <textarea
          aria-label="Your question"
          style={{ ...s.input, minHeight: 56, resize: 'vertical' }}
          value={question}
          placeholder="How do I…? (Enter to send, Shift+Enter for a new line)"
          maxLength={2000}
          onChange={(e) => setQuestion(e.target.value)}
          onKeyDown={(e) => { if (e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); void send(); } }}
        />
        <div style={{ ...s.row, justifyContent: 'space-between', marginTop: 6 }}>
          <span style={{ fontSize: 11, color: colors.faint }}>Only questions about Cactus. No session data is sent.</span>
          <Button kind="primary" small onClick={() => void send()} disabled={busy || !question.trim()}>Ask</Button>
        </div>
      </div>
    </div>
  );
}

function IconBot() {
  return (
    <svg width="22" height="22" viewBox="0 0 24 24" fill="none" aria-hidden="true">
      <path d="M12 3v3" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" />
      <circle cx="12" cy="2.6" r="1.1" fill="currentColor" />
      <rect x="4" y="6.5" width="16" height="12" rx="3.5" stroke="currentColor" strokeWidth="1.6" />
      <circle cx="9" cy="12" r="1.5" fill="currentColor" />
      <circle cx="15" cy="12" r="1.5" fill="currentColor" />
      <path d="M9.5 15.5h5" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" />
      <path d="M2 11v3M22 11v3" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" />
    </svg>
  );
}

const styles: Record<string, CSSProperties> = {
  fab: { display: 'flex', alignItems: 'center', gap: 8, width: '100%', minHeight: 36, padding: '6px 10px', borderRadius: 8, border: `1px solid ${colors.borderStrong}`, backgroundColor: colors.surface, color: colors.text, fontFamily: 'inherit', fontSize: 13, fontWeight: 550, textAlign: 'left', cursor: 'pointer' },
  fabOpen: { backgroundColor: colors.primaryBg, border: `1px solid ${colors.primary}` },
  // Next to the sidebar (244px wide), at the bottom, over the page.
  panel: { position: 'fixed', left: 256, bottom: 16, width: 400, maxWidth: 'calc(100vw - 272px)', height: 560, maxHeight: 'calc(100vh - 32px)', display: 'flex', flexDirection: 'column', backgroundColor: colors.surfaceRaised, border: `1px solid ${colors.border}`, borderRadius: 12, boxShadow: colors.shadow, zIndex: 90, fontSize: 13, color: colors.text },
  log: { flex: 1, overflowY: 'auto', padding: 12, display: 'flex', flexDirection: 'column', gap: 8 },
  bubble: { padding: '8px 10px', borderRadius: 10, maxWidth: '92%', lineHeight: 1.45, overflowWrap: 'anywhere' },
  bot: { alignSelf: 'flex-start', backgroundColor: colors.surface, border: `1px solid ${colors.border}` },
  user: { alignSelf: 'flex-end', backgroundColor: colors.primaryBg },
  failed: { alignSelf: 'flex-start', backgroundColor: colors.dangerBg, color: colors.danger },
};
