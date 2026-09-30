/**
 * The help assistant: a button at the bottom of the sidebar that opens a small
 * chat about Cactus (api/routes/assistant.py).
 *
 * The answers come from the documentation only, on the analyses' cheapest
 * model; each one lists the pages it drew on, linked to the Documentation
 * page. The conversation lives in this component (and is lost on reload): the
 * server keeps nothing, and the last turns are sent back with each question.
 * Off with `assistant: false` in Settings: the button is then not shown.
 */

import { useEffect, useRef, useState, type CSSProperties } from 'react';
import * as api from '../api';
import type { AssistantSource, AssistantStatus, AssistantTurn } from '../types';
import { Button, colors, s } from '../ui';
import { Markdown } from './Markdown';

interface Message extends AssistantTurn {
  sources?: AssistantSource[];
  error?: boolean;
}

const INTRO = 'Ask me how to use Cactus: starting sessions, settings, permissions, reports, budgets, '
  + 'troubleshooting. I answer from the documentation only, and link the pages I used.';

export function AssistantButton({ refreshKey = 0 }: { refreshKey?: number }) {
  const [status, setStatus] = useState<AssistantStatus | null>(null);
  const [open, setOpen] = useState(false);

  // Read again when the page changes: turning it off in Settings hides the button.
  useEffect(() => {
    api.getAssistant().then(setStatus).catch(() => setStatus(null));
  }, [refreshKey]);

  if (!status?.enabled) return null;
  return (
    <>
      <button type="button" title="Ask the Cactus assistant" aria-label="Ask the Cactus assistant" aria-expanded={open}
        onClick={() => setOpen(!open)} style={{ ...styles.fab, ...(open ? styles.fabOpen : {}) }}>
        <IconChat />
      </button>
      {open && <AssistantPanel model={status.model} onClose={() => setOpen(false)} />}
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
    const history = messages.filter((m) => !m.error).map(({ role, text: t }) => ({ role, text: t }));
    setMessages([...messages, { role: 'user', text }]);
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
            {m.role === 'user' || m.error ? <span style={{ whiteSpace: 'pre-wrap' }}>{m.text}</span> : <Markdown text={m.text} />}
            {m.sources && m.sources.length > 0 && (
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

function IconChat() {
  return (
    <svg width="16" height="16" viewBox="0 0 16 16" fill="none" aria-hidden="true">
      <path d="M2.5 3.5a1.5 1.5 0 0 1 1.5-1.5h8a1.5 1.5 0 0 1 1.5 1.5v6a1.5 1.5 0 0 1-1.5 1.5H7l-3 2.5V11a1.5 1.5 0 0 1-1.5-1.5v-6Z" stroke="currentColor" strokeWidth="1.4" strokeLinejoin="round" />
      <path d="M6.3 5.6a1.7 1.7 0 1 1 2.4 1.6c-.5.2-.7.5-.7 1" stroke="currentColor" strokeWidth="1.3" strokeLinecap="round" />
      <circle cx="8" cy="9.4" r=".7" fill="currentColor" />
    </svg>
  );
}

const styles: Record<string, CSSProperties> = {
  fab: { display: 'flex', alignItems: 'center', justifyContent: 'center', width: 32, height: 32, borderRadius: '50%', border: `1px solid ${colors.border}`, backgroundColor: colors.bg, color: colors.primary, cursor: 'pointer', flexShrink: 0 },
  fabOpen: { backgroundColor: colors.primaryBg },
  // Next to the sidebar (244px wide), at the bottom, over the page.
  panel: { position: 'fixed', left: 256, bottom: 16, width: 400, maxWidth: 'calc(100vw - 272px)', height: 560, maxHeight: 'calc(100vh - 32px)', display: 'flex', flexDirection: 'column', backgroundColor: colors.surfaceRaised, border: `1px solid ${colors.border}`, borderRadius: 12, boxShadow: colors.shadow, zIndex: 90, fontSize: 13, color: colors.text },
  log: { flex: 1, overflowY: 'auto', padding: 12, display: 'flex', flexDirection: 'column', gap: 8 },
  bubble: { padding: '8px 10px', borderRadius: 10, maxWidth: '92%', lineHeight: 1.45, overflowWrap: 'anywhere' },
  bot: { alignSelf: 'flex-start', backgroundColor: colors.surface, border: `1px solid ${colors.border}` },
  user: { alignSelf: 'flex-end', backgroundColor: colors.primaryBg },
  failed: { alignSelf: 'flex-start', backgroundColor: colors.dangerBg, color: colors.danger },
};
