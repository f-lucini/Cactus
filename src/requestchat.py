"""
Permission requests answered in a session's own chat: a remote session's on
its instance (remotehost.py), a local session's on this computer
(localchat.py, `channel.notify`).

Each request is shown with what an answer applies to, by risk:

- low (no deterministic warning, and, with the checks on, Access Analyzer
  and the AI review found nothing): Approve and Deny buttons;
- high: denied by a button, approved only with a code from the authenticator
  app (`channel.totp`): its "Approve with code" button asks for the code in a
  message the app opens the reply to at once (Messenger.ask), or the code is
  sent in reply to the request's message, or as `/approve r<n> <code>`; the
  button itself approves nothing. Without an authenticator it cannot be
  approved from the chat at all. Five wrong codes and the session takes none.

A request whose statements (or hosts) and warnings do not fit one message
is shown over several (channel.MAX_PARTS at most), the buttons on the last.
One that does not fit even so, or whose text was masked, can only be denied
from the chat: the agent may have made it so. What the chat shows is the container's text, marked as
such (channel.untrusted). The class here is a mixin: the session's chat
gives it the messenger, the buttons and the store, and decides how an answer
is applied (`apply_answer`).
"""

import hashlib
import json
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Optional

from . import totp
from .channel import MAX_PARTS, message, part_messages, untrusted, untrusted_parts

# A permission request's id is its number (permissions.py: req-<n>.json); typed with or without "req-".
REQUEST_ID = re.compile(r"^(?:req-)?(\d{1,20})$")
# What the chat calls a request: r1, r2... in the order shown, never reused in a session (typed on a phone).
REQUEST_ALIAS = re.compile(r"^r(\d{1,6})$")
CODE = re.compile(r"^\d{6}$")
# Wrong authenticator codes a session takes before it stops taking any: whoever holds the chat could
# otherwise try codes until one matches.
MAX_CODE_FAILURES = 5
# A request's reason and its expected calls, each, as the phone shows them: after what an answer applies to,
# so the agent's own words cannot push that out of the message.
SUMMARY_TEXT_CHARS = 300


def _short(text: str) -> str:
    return text if len(text) <= SUMMARY_TEXT_CHARS else text[:SUMMARY_TEXT_CHARS].rstrip() + " [... cut]"


def _explained(request: Any) -> str:
    """The agent's reason and expected calls, each cut to SUMMARY_TEXT_CHARS."""
    lines = [f"Why: {_short(request.reason)}"]
    if request.expected_calls:
        lines.append("Calls: " + _short("; ".join(request.expected_calls)))
    return "\n".join(lines)


def phone_summary(request: Any, account: str, warnings: list[str], analyzer: list[str],
                  removing: list[str]) -> tuple[str, str]:
    """
    A permission request as a phone shows it, without the terminal's frame,
    in two parts: what an answer applies to (the profile, one statement per
    line, what it gives back) with the warnings and the checks' findings,
    which must be shown whole for it to be approved there; then the
    agent's reason and calls, cut. All of it is the agent's text, shown as
    such by the caller.
    """
    lines = [f"Profile {request.profile} (account {account})"]

    def listed(statement: dict[str, Any], key: str) -> str:
        # NotAction and NotResource say the opposite: every one but those.
        parts = []
        for name, label in ((key, ""), ("Not" + key, f"NOT {key.lower()}s: ")):
            if name in statement:
                value = statement[name]
                parts.append(label + (", ".join(map(str, value)) if isinstance(value, list) else str(value)))
        return " and ".join(parts)

    for statement in request.statements:
        line = f"{statement.get('Effect', 'Allow')} {listed(statement, 'Action')} on {listed(statement, 'Resource')}"
        if statement.get("Condition"):
            line += " if " + json.dumps(statement["Condition"], separators=(",", ":"))
        lines.append(line)
    lines += [f"Gives back: {r}" for r in removing] + [f"! {w}" for w in warnings] + [f"* {a}" for a in analyzer]
    return "\n".join(lines), _explained(request)


def phone_network_summary(request: Any, warnings: list[str]) -> tuple[str, str]:
    """A network request as a phone shows it: the hosts (HTTPS) and the warnings, then why, as phone_summary."""
    lines = ["Hosts (HTTPS): " + ", ".join(request.hosts)] + [f"! {w}" for w in warnings]
    return "\n".join(lines), _explained(request)


def request_digest(data: Any) -> str:
    """
    A request's fingerprint, as read: what an answer from the chat carries,
    so that a version other than the one shown is never the one applied.
    """
    return hashlib.sha256(json.dumps(data, sort_keys=True, default=str).encode()).hexdigest()[:12]


def first_warning(warnings: list[str], notes: list[str]) -> str:
    """The warning a request's header shows: the checks' own before the notes on how it was written."""
    return next((w for w in warnings if w not in notes), warnings[0] if warnings else "")


@dataclass
class Pending:
    """A permission request shown on the channel: what was shown is what an answer applies to."""

    incoming: Any
    kind: str  # "aws" or "network"
    tier: str  # "low" or "high"
    summary: str  # what an answer applies to: approved only when the chat shows all of it
    checks: Any = None
    message_id: Optional[str] = None
    reason: str = ""
    digest: str = ""
    alias: str = ""  # r<n>: what the chat calls it
    explained: str = ""  # the agent's reason and calls, cut
    whole: bool = True  # the summary shown in full: otherwise it can only be denied here
    part_ids: list[str] = field(default_factory=list)  # the messages before the last, when it took several
    prompt_ids: list[str] = field(default_factory=list)  # the messages asking for its code (ask_code)
    # The request as the Web UI's request card takes it (api/models.py PermissionRequestInfo): what a remote
    # session shows the computer, which answers it too (remotelive.py).
    info: dict[str, Any] = field(default_factory=dict)


def _received() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _eof(_prompt: str) -> str:
    """No one to answer on: what a session with no terminal says."""
    raise EOFError


class RequestAnswers:
    """
    The requests part of a session's chat. The class using it has: `session`
    (the Session), `messenger` (None: no chat), `buttons` (channel.Buttons),
    `store` (the ChannelStore with the authenticator's seed), `sent` (request
    id -> Pending), `_request_count`, `code_failures`, and `send`,
    `_quietly`, `log_decision`, `totp_on`, `buttons_shown`, `channel_user`.
    """

    session: Any
    messenger: Any
    buttons: Any
    store: Any
    sent: dict[str, Pending]
    _request_count: int
    code_failures: int

    # --- what the session's chat decides ------------------------------------------

    def request_checks(self, incoming: Any, state: Any, request: Any, warnings: list[str]) -> Any:
        """The checks on a request (Access Analyzer, the AI review): the session's own."""
        return self.session._check_policy(state, request.statements, request, warnings)

    def reject_unreadable(self, incoming: Any) -> None:
        """A request that cannot be applied as sent: returned to the agent, which fixes it and asks again."""
        self.session._handle_request(incoming, _eof)

    def give_back(self, incoming: Any) -> None:
        """A request that only gives permissions back: applied at once, nothing to ask."""
        self.session._handle_request(incoming, _eof)

    def shown_here(self, incoming: Any) -> bool:
        """Whether the chat takes this request at all (here every one: those it cannot apply, it returns)."""
        return True

    def still_waiting(self, incoming: Any) -> bool:
        """Whether a request is still unanswered once its checks ran: here, nobody else answers."""
        return True

    def apply_answer(self, pending: Pending, approve: bool) -> Optional[str]:
        """The answer applied to the session: None, or why it was not (answered elsewhere first)."""
        answer = "y" if approve else "n"
        if pending.kind == "aws":
            self.session._handle_request(pending.incoming, lambda _prompt: answer, checks=pending.checks)
        else:
            self.session._handle_request(pending.incoming, lambda _prompt: answer)
        return None

    def dropped(self, request_id: str, why: str) -> None:
        """A request shown here that is no longer this chat's to answer: its buttons go, and the chat is told why."""
        pending = self.sent.pop(request_id, None)
        if pending is None:
            return
        self.buttons.revoke(request_id)
        messenger = self.messenger
        if pending.message_id and messenger and messenger.supports_buttons:
            self._quietly(lambda: messenger.clear_buttons(pending.message_id))
        self.send(f"{pending.alias}: {why}.")

    # --- requests -----------------------------------------------------------------

    def scan_requests(self) -> None:
        channel = self.session._channel if self.session else None
        if channel is None:
            return
        for incoming in channel.pending():
            if incoming.id in self.sent or not self.shown_here(incoming):
                continue
            if self.messenger is None:
                self.session._handle_request(incoming, _eof)  # nobody to ask: refused as with no terminal
                continue
            pending = self.classify(incoming)
            if pending is not None and self.still_waiting(incoming):
                self.sent[incoming.id] = pending
                self.show(pending)

    def classify(self, incoming: Any) -> Optional[Pending]:
        """What the request is and how risky; None when it was returned at once (unreadable, git push)."""
        from .permissions import (TYPE_GIT_PUSH, TYPE_NETWORK, RequestError, check_network_request, check_request,
                                  request_type)
        from .policies import PolicyError
        from .session import describe_grant

        session = self.session
        kind = request_type(incoming.data)
        digest = request_digest(incoming.data)
        try:
            if kind == TYPE_GIT_PUSH:
                raise RequestError("no git push in a remote session")
            if kind == TYPE_NETWORK:
                request = session.prepare_network_request(incoming)
                warnings = check_network_request(request)
                summary, explained = phone_network_summary(request, warnings)
                info = {"id": request.id, "type": TYPE_NETWORK, "profile": "", "reason": request.reason,
                        "statements": [], "hosts": list(request.hosts), "expected_calls": list(request.expected_calls),
                        "warnings": warnings, "analysis": {"status": "off"}, "received_at": _received()}
                return Pending(incoming, "network", "high" if warnings else "low", summary,
                               reason=first_warning(warnings, request.notes), digest=digest, explained=explained,
                               info=info)
            request, state, removed, _candidate = session.prepare_request(incoming)
        except (RequestError, PolicyError):
            self.reject_unreadable(incoming)  # returned to the agent as it cannot be applied
            return None
        if not request.statements:
            self.give_back(incoming)
            return None
        warnings = check_request(request)
        checks = self.request_checks(incoming, state, request, warnings)
        # High risk: a deterministic warning (wildcards, sensitive actions, no expected calls), or, with the checks
        # on (Access Analyzer, the AI review), a finding or a check that could not run. With them off, the
        # deterministic warnings alone decide.
        risky = warnings or (session.checks_enabled and (not checks.clean or checks.errors))
        if warnings:
            reason = first_warning(warnings, request.notes)
        else:
            reason = (checks.describe() or checks.errors or [""])[0] if risky else ""
        summary, explained = phone_summary(request, state.account_id, warnings, checks.describe(),
                                           [describe_grant(g) for g in removed])
        info = {"id": request.id, "type": "aws-policy", "profile": request.profile, "reason": request.reason,
                "statements": request.statements, "expected_calls": list(request.expected_calls),
                "warnings": warnings, "remove": [{"id": g.id, "scope": g.scope, "statements": g.statements}
                                                 for g in removed],
                "analysis": {"status": "done", "clean": checks.clean, "lines": checks.describe(),
                             "fixed_statements": checks.fixed_statements} if session.checks_enabled
                else {"status": "off"}, "received_at": _received()}
        return Pending(incoming, "aws", "high" if risky else "low", summary, checks=checks, reason=str(reason),
                       digest=digest, explained=explained, info=info)

    def show(self, pending: Pending) -> None:
        request_id = pending.incoming.id
        self._request_count += 1
        pending.alias = f"r{self._request_count}"
        what = "AWS access" if pending.kind == "aws" else "network access"
        deny = self.buttons.issue("deny", request_id)
        if pending.tier == "low":
            checked = ("" if pending.kind != "aws" else "; the checks found nothing" if self.session.checks_enabled
                       else "; Access Analyzer and the AI review are off")
            head = f"{pending.alias} · {what}, low risk (no warning{checked})."
            if not self.buttons_shown:
                head += f"\n/approve {pending.alias}, /deny {pending.alias}"
            buttons = [("Approve", self.buttons.issue("approve", request_id)), ("Deny", deny)]
        elif self.totp_on:
            head = (f"{pending.alias} · {what}, HIGH RISK: {untrusted(pending.reason, 300)[2:]}\n"
                    f"To approve it you need the 6-digit code of your authenticator app (cactus): press "
                    f"Approve with code, or reply to this message with the code.")
            buttons = [("Approve with code", self.buttons.issue("code", request_id)), ("Deny", deny)]
        else:
            head = (f"{pending.alias} · {what}, HIGH RISK: {untrusted(pending.reason, 300)[2:]}\n"
                    "No authenticator app is set up, so it cannot be approved from here: deny it, or leave it waiting.")
            buttons = [("Deny", deny)]
        if pending.tier == "high" and not self.buttons_shown:
            head += f"\n/deny {pending.alias}"
        # Approved only as shown: every statement (or host), warning and finding, over several messages when one
        # cannot carry them (the buttons on the last); the agent's reason and calls follow, cut.
        parts = untrusted_parts(pending.summary)
        texts = part_messages(head, ["Asked by the agent:\n" + parts[0], *parts[1:]],
                              untrusted(pending.explained) if pending.explained else "",
                              pending.alias) if parts else None
        if texts:
            pending.part_ids, leading = self.send_leading(texts[:-1])
            texts = texts if leading else None
        pending.whole = texts is not None
        if texts:
            pending.message_id = self.send(texts[-1], buttons)
            return
        # Masked, longer than MAX_PARTS messages, or a part the service refused: the agent may have made it so,
        # and it can only be denied here.
        self.buttons.revoke(request_id)
        buttons = [("Deny", self.buttons.issue("deny", request_id))]
        head = (f"{pending.alias} · {what}: cannot be shown here in full (even over {MAX_PARTS} messages), so it "
                f"cannot be approved from the mobile device. Deny it (the agent can split it into smaller requests), "
                f"or leave it waiting." + ("" if self.buttons_shown else f"\n/deny {pending.alias}"))
        body = "Asked by the agent:\n" + untrusted("\n".join(p for p in (pending.summary, pending.explained) if p))
        pending.message_id = self.send(message(head, body), buttons)

    def send_leading(self, texts: list[str]) -> tuple[list[str], bool]:
        """
        The messages before a request's or a tool call's last (which carries
        the buttons), in order: their ids, and whether every one was sent
        (one refused, and what the last approves was not all shown).
        """
        ids = []
        for text in texts:
            sent = self.send(text)
            if not sent:
                return ids, False
            ids.append(sent)
        return ids, True

    def forget_code(self, message_id: Optional[str]) -> None:
        """
        A message that carries a code, deleted whatever becomes of it (a
        request unknown, low risk or not approvable here): the authenticator's
        seed is the same for every session's chat, each of which remembers
        only the codes it took itself.
        """
        messenger = self.messenger
        if message_id and messenger:
            self._quietly(lambda: messenger.delete(message_id))

    def check_code(self, code: str) -> str:
        """
        "ok" (taken: not again in this session), "used" (right, but its time
        step was taken already: not a wrong code, the next one will do), or
        "wrong".
        """
        seed = self.store.totp_seed()
        if not seed:
            return "wrong"
        last = self.store.totp_last_step()
        step = totp.verify(seed, code, last)
        if step is not None:
            self.store.save_totp_step(step)
            return "ok"
        if last is not None and (earlier := totp.verify(seed, code)) is not None and earlier <= last:
            return "used"
        return "wrong"

    def request_of(self, name: str) -> Optional[str]:
        """The waiting request a name means: its alias (r1), or its own id (with or without req-)."""
        alias = REQUEST_ALIAS.match(name.lower())
        if alias:
            return next((rid for rid, p in self.sent.items() if p.alias == f"r{alias.group(1)}"), None)
        found = REQUEST_ID.match(name)
        return found.group(1) if found and found.group(1) in self.sent else None

    def on_request_reply(self, event: Any) -> bool:
        """
        A reply to a permission request's own message: a code approves that
        request (and no other), "deny" or "no" denies it. The request is the
        one the reply points at, so a request shown later cannot take the code.
        False when the reply is to another message.
        """
        request_id = next((rid for rid, p in self.sent.items()
                           if event.reply_to and (p.message_id == event.reply_to or event.reply_to in p.part_ids
                                                  or event.reply_to in p.prompt_ids)),
                          None)
        if request_id is None:
            return False
        answer = event.text.strip()
        if CODE.match(answer):
            self.answer(request_id, approve=True, code=answer, message_id=event.message_id)
        elif answer.lower().lstrip("/") in ("deny", "no", "n"):
            self.answer(request_id, approve=False, code=None)
        else:
            if answer.isdigit():
                self.forget_code(event.message_id)  # a code mistyped is still most of one
            self.ask_code(request_id, f"{self.sent[request_id].alias}: that is not a 6-digit code.")
        return True

    def ask_code(self, request_id: str, before: str = "") -> None:
        """
        The code of a high-risk request asked for in a message of its own, which the app opens the reply to at
        once (the "Approve with code" button, or a code to type again): the reply approves that request alone.
        A request that cannot be approved here says why instead.
        """
        pending = self.sent.get(request_id)
        if pending is None:
            self.send("That request is no longer waiting.")
            return
        if pending.tier != "high":
            self.send(f"{pending.alias} needs no code: use its Approve button.")
            return
        if not pending.whole or not self.totp_on:
            self.answer(request_id, approve=True, code=None)  # a high-risk one: says why it cannot be approved here
            return
        if self.code_failures >= MAX_CODE_FAILURES:
            self.send(f"{pending.alias}: this session takes no more codes after {MAX_CODE_FAILURES} wrong ones: deny it, "
                      f"or answer it at your computer.")
            return
        messenger = self.messenger
        if messenger is None:
            return
        text = ((before + "\n") if before else "") + (
            f"{pending.alias}: type the 6-digit code from your authenticator app (cactus) to approve it, or deny.")
        sent = None
        try:
            sent = messenger.ask(text, "6-digit code")
        except Exception:  # the service refused the reply markup: a plain message, replied to by hand
            sent = self.send(text)
        if sent:
            pending.prompt_ids.append(sent)

    def answer_command(self, approve: bool, args: list[str], message_id: Optional[str]) -> None:
        """
        /approve or /deny with its arguments, in either order: the request's
        name and, for a high-risk approval, a code. An argument shaped like a
        code is a code, never a request's name (a request whose id has six
        digits is still r<n> or req-<id>): its message is deleted, the code
        spent, and never repeated in the chat.
        """
        codes = [a for a in args if CODE.match(a)]
        names = [a for a in args if not CODE.match(a)]
        if not names:
            self.forget_code(message_id)
            for code in codes:
                self.check_code(code)
            self.send("Which request? /approve r1 <code>, or reply to the request's message with the code.")
            return
        for extra in codes[1:]:
            self.check_code(extra)
        code = codes[0] if codes else (names[1] if len(names) > 1 else None)  # answer() deletes its message
        self.answer(names[0], approve=approve, code=code, message_id=message_id)

    def answer(self, name: str, approve: bool, code: Optional[str], message_id: Optional[str] = None) -> None:
        if code:
            self.forget_code(message_id)  # the code does not stay in the chat, whatever the answer
        verified: list[str] = []
        try:
            self._answer(name, approve, code, message_id, verified)
        finally:
            if code and CODE.match(code) and not verified:
                self.check_code(code)  # seen in the chat: spent, whatever became of the answer

    def _answer(self, name: str, approve: bool, code: Optional[str], message_id: Optional[str],
                verified: list[str]) -> None:
        request_id = self.request_of(name)
        if request_id is None:
            if name.isdigit():
                # Perhaps a code mistyped, still most of one: deleted, never repeated in the chat.
                self.forget_code(message_id)
                self.send("No such request is waiting.")
            else:
                self.send(f"No request {untrusted(name, 30)[2:]} is waiting.")
            return
        pending = self.sent[request_id]
        used_code = False
        if approve and not pending.whole:
            self.send(f"{pending.alias} could not be shown here in full: it cannot be approved from the mobile "
                      f"device, only denied.")
            return
        if approve and pending.tier == "high":
            if not self.totp_on:
                self.send(f"{pending.alias} is high risk: it cannot be approved from the mobile device.")
                return
            if self.code_failures >= MAX_CODE_FAILURES:
                self.send(f"{pending.alias} is high risk, and this session takes no more codes after "
                          f"{MAX_CODE_FAILURES} wrong ones: /deny it, or answer it at your computer.")
                return
            if not code or not CODE.match(code):
                # Not a try at a code: a slip, not counted against the session. The code is asked for.
                self.ask_code(request_id, f"{pending.alias} is high risk: it needs a code from your authenticator app.")
                return
            verdict = self.check_code(code)
            verified.append(code)
            if verdict == "used":
                self.ask_code(request_id, "That code was already used: nothing was approved. Wait for the next one "
                                          "in your authenticator app (a new one every 30 seconds).")
                return
            if verdict != "ok":
                self.code_failures += 1
                self.log_decision(action="wrong-code", request=request_id, channel_user=self.channel_user)
                left = MAX_CODE_FAILURES - self.code_failures
                if left:
                    self.ask_code(request_id, f"That code is wrong or expired: nothing was approved. {left} more wrong "
                                              f"codes and this session takes none.")
                else:
                    self.send("That code is wrong or expired: nothing was approved. This session takes no more codes: "
                              "if you did not type them, someone else holds this chat; /revoke takes the session's "
                              "AWS access away.")
                return
            used_code = True
        why = self.apply_answer(pending, approve)
        if why:
            self.dropped(request_id, why)
            return
        del self.sent[request_id]
        self.buttons.revoke(request_id)
        messenger = self.messenger
        if pending.message_id and messenger and messenger.supports_buttons:
            self._quietly(lambda: messenger.clear_buttons(pending.message_id))
        self.log_decision(action="approve" if approve else "deny", request=request_id, tier=pending.tier,
                          kind=pending.kind, digest=pending.digest, code=used_code, channel_user=self.channel_user)
        self.send(f"{pending.alias}: {'approved for this session' if approve else 'denied'}.")
