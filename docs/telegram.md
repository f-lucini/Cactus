# Telegram

*Experimental.* Cactus reaches you in Telegram on your phone: remote sessions' chats, local sessions' chats when you turn them on, AWS sign-ins, and commands for your computer. You make **one bot**, once; Cactus makes the others.

<!-- cards -->
- 📱 [Local sessions](#a-local-sessions-chat): with `channel.notify`, a chat to answer their requests and read their alerts.
- 🙋 [Approvals](#security): answer requests and tool calls; high-risk ones need your authenticator code.
- 🪪 [AWS sign-in](#the-companion-signing-in-on-your-mobile-device): the companion renews a remote session's credentials from your phone.
- 📱 [Voice and commands](#commands-in-your-cactus-chat): talk to remote sessions; resume, continue or start sessions from your chat.

**In short:** create a bot with @BotFather, paste its token in *Mobile › Status* and *Pair*, set `channel.type: telegram`.

<img src="images/session-chat-android.png" alt="A remote session's chat on a phone: the agent's reply, a tool-call request, and Allow / Always / Deny buttons" width="340">

## Setting up the bot

1. In Telegram, open **@BotFather**, send `/newbot`, choose a name and username, copy the token.
2. *Mobile › Status*: paste the token, *Pair*, open the link on your phone and tap *Start* (or `cactus setup channel`).
3. Set `channel.type: telegram`. *Send a test message* (`cactus setup channel test`) checks it.

The token and pairing stay in `~/.cactus/channel/` (0600), never in the config file.

| Setting | Default | What it does |
|---|---|---|
| `channel.type` | none | `telegram`: on |
| `channel.notify` | `false` | Local sessions started from the Web UI or VS Code get a [chat of their own](#a-local-sessions-chat), to answer their requests there too; remote sessions always have one |
| `channel.agent_replies` | `true` | The agent's reply at each turn's end, and its last message when the session ends during a turn; `false`: only that it ended |
| `channel.totp` | on once an authenticator is set up | High-risk requests need an authenticator code; off, or without an authenticator, they cannot be approved from the phone at all |
| `channel.voice` | `false` | Voice messages to remote sessions, transcribed on the instance, sent after `/y` |
| `channel.voice_languages` | any | The languages you speak in them (`[it, en]`): set it if you mix languages or speak one with an accent, so that English spoken with an Italian accent is not written as Italian |
| `channel.commands` | `false` | Your cactus chat takes [commands](#commands-in-your-cactus-chat) |

![Mobile › Status: pairing Telegram, the authenticator and the companion; the bar above holds what reaches the phone](images/mobile-status.png)

**The authenticator** (recommended): *Set it up* (`cactus setup channel --totp`) shows a QR code and key for your app, kept once a code matches. The QR needs `qrencode` (`./install.sh`, `apt` or `brew`); without it, type the key. Every remote session's instance gets that seed, so [starting an instance from the chat](#commands-in-your-cactus-chat) uses a second entry (`--totp-starts`) whose seed never leaves your computer: a code typed in a session's chat works for 30 seconds in any chat that has not seen it, and must not start an instance.

A remote session's chat and commands: [Following it on Telegram](remote.md#following-it-on-telegram).

## A local session's chat

With `channel.notify: true` (*Mobile*, in the bar, or one session's `-s channel.notify=true`), a local session started from the Web UI or VS Code gets a [session bot](#session-bots-made-for-you) of its own while it runs:

- **Its permission requests**, AWS and network, answerable there or on the computer: the first answer counts, and the other side shows it at once. Low risk (no warning: no wildcard, sensitive action or missing expected calls; with the [checks](permission-requests.md#checks-before-you-answer) on, they also found nothing): *Approve* and *Deny*. High risk: *Deny*, or *Approve with code*, which asks for a code from your [authenticator](#setting-up-the-bot) in a message Telegram opens the reply to at once: type the six digits and send (replying to the request with the code works too; a wrong or used code asks again). Without an authenticator only the computer approves it. Git pushes are reviewed on the computer, with their diff. A request the agent rewrote after it was shown is not applied, and is shown again.
- **Its alerts**: the live monitor, the budget, an expired sign-in, a usage limit; the monitor's and the budget's come with *Revoke AWS credentials* and *End the session*. Nothing that needs no answer (a login renewed, credentials rotated).
- **`/status`, `/stop`, `/revoke`, `/help`.** Text typed there never reaches the agent: type its instructions in the editor.

**Current limit:** a session started in a terminal (`cactus start`) gets no chat: its requests are answered only at the terminal's prompt. Start it from the Web UI or VS Code to answer from the phone. A session bot's token stays on your computer: it is kept, not replaced, when the session ends.

## Commands in your cactus chat

With `channel.commands` (*Mobile*, in the bar), your cactus chat is a remote control for this computer:

| Command | What it does |
|---|---|
| `/sessions` | Local sessions waiting at their [usage limit](usage-limits.md) (`L1`…) with *resume then*, *resume now*, *cancel resume*; remote sessions with work on their instance (`R1`…) with *continue* |
| `/resume L1 [HH:MM \| +2h \| now]` | Resume local session `L1`'s agent, or the editor's CLI in its container; no code needed |
| `/continue R1 [HH:MM \| +2h] [task]` | [Continue](remote.md#continuing-a-session-on-its-instance) a remote session, now or at that time |
| `/new [template] task` | A remote session on a [new folder](remote.md#on-a-new-folder), from a template (default `remote.template`) |
| `/schedule`, `/cancel <job>` | What is scheduled, and cancel it |
| `/help` | The commands |

- **Starting an instance** (`/continue`, `/new`) costs money and sends your AWS credentials, so the chat shows the plan and waits for a code from your [authenticator](#setting-up-the-bot)'s entry for starts (reply within 10 minutes). Without that entry it is refused.
- **The plan is your settings'**: the chat picks a session, template and task, never profiles, policies or permissions.
- **Read only while your computer runs** `cactus-ui` or `cactus schedule run`. Off or asleep, the chat waits.

## Session bots, made for you

Each remote session, and each local one with `channel.notify`, has a bot of its own, made by your cactus bot, so sessions never mix.

1. **Once**: turn on **Bot Management Mode** for your cactus bot in @BotFather's Mini App (*Open* › the bot › *Bot Settings* › *Bot Management Mode*). Telegram can take about 20 minutes to apply it.
2. **When a session needs a bot**, tap *New session bot* in your cactus chat and confirm. Later sessions reuse it; sessions at the same time get one each, up to ten. `cactus setup channel bots --add` makes one ahead of time.

Each bot answers only you. A remote session's bot token is replaced once its work is back; a local session's never leaves your computer, so it is kept. `cactus setup channel bots` lists them; *Mobile › Status › Give them up* (`--cleanup`) re-keys the unused ones, takes Cactus's name and menu off, and forgets them. The Bot API cannot delete bots: use @BotFather's `/deletebot`, or keep them, free. [Why](design/remote.md#two-kinds-of-bot).

## The companion: signing in on your mobile device

With `remote.mobile_signin` (off by default: [its risk](remote.md#your-credentials-the-mobile-sign-in)), a remote session asks you, about 20 minutes before your credentials end, to sign in to AWS on your phone, as `aws sso login` does. The companion is your cactus bot's Mini App, opened only from your cactus chat. **You need** session profiles that sign in with IAM Identity Center (`sso_start_url` or an `sso-session`), on one portal per session, and `qrencode`.

1. **Host its page**: *Remote › Configure › Set up…* with *Sign in on your mobile device* ticked (pairing also does it).
2. **Pair it**: *Mobile › Status › Pair the companion* (`cactus setup channel companion`) shows a QR code, and puts *Pair* and a *Companion* menu button in your cactus chat. Tap *Pair*, scan, check the four groups match, and choose a phrase you will recognise.
3. **Sign in when asked**: tap *Sign in* under the session's message. The companion opens with your phrase (no phrase: close it). Sign in to AWS and allow *cactus-companion*.
4. **Send the reply**: the browser ends on a page that cannot load. Copy its address, paste it into the companion, *Continue*, *Copy*, then *Open the session's chat* and send the reply (`cactus-signin:...`). The session answers *Signed in*.

- **The QR code** holds a key shared with your computer. Pair again when you add a portal, or with *New key* if someone saw it.
- **No *Sign in* button?** Open *Companion* from the chat's menu and paste the request the session's chat shows.

<p>
<img src="images/companion-pair.png" alt="The companion pairing screen: a fingerprint to compare and a phrase to choose" width="250">
&nbsp;
<img src="images/companion-request.png" alt="A sign-in request in the companion: your phrase, the portal, and Sign in to AWS" width="250">
&nbsp;
<img src="images/companion-signedin.png" alt="The companion after signing in: Copy, then Open the session's chat" width="250">
</p>

*Pairing (left), a request showing your phrase and portal (middle), the sealed reply to send (right).*

### Where the companion's page lives

In your `remote.profile` account, stack **`cactus-companion`**: a private S3 bucket read only by CloudFront, at an address like `https://d111abcdef.cloudfront.net/`. It holds no secret. The first deployment takes a few minutes. Cost: CloudFront's free tier and cents a month; *Clean up* removes it once no open session may ask for a sign-in.

Your computer checks the page is the one it sent before every button that opens it; a Cactus update sends the new one at the next session start. If the page was changed outside Cactus, or sent from another computer sharing `remote.profile`, there is no button: pair again with a new key (*Mobile › Status › New key*, `cactus setup channel companion --new`). Only someone allowed to change its bucket or distribution could change it (the agent's sessions cannot): [why](design/remote.md#its-hosting).

![cactus setup channel companion: hosting the page, then the QR code and fingerprint to scan](images/companion-pairing-terminal.png)

## Security

### One rule against phishing

**Cactus never asks you in the chat for a password, a sign-in code or an MFA code, and never sends a link to sign in to AWS.** The only code you type is from your authenticator's *cactus* entry (*cactus starts* in your cactus chat), for a request or plan Cactus just showed. AWS sign-ins happen only in your companion, which shows your phrase. A sign-in address or link pasted into a chat is deleted at once, with a warning.

### What else to know

- **Not end-to-end encrypted**: Telegram keeps bot chats; `channel.agent_replies: false` keeps the agent's words out.
- **Only you are read**, in your private chat with each bot. Your cactus bot's token stays on your computer; an instance gets only its session bot's.
- **Whoever holds your chat** can answer the agent and approve low-risk requests (a remote session's, and a local one's with `channel.notify`), and with `channel.commands` list your sessions and resume a local one. High-risk requests and starting an instance need your authenticator code; five wrong codes end that. Messages carrying a code are deleted, and the code is spent wherever it lands. Each instance remembers only the codes it took, so within a code's 30 seconds whoever holds your chat can repeat it to another session's bot: that approves at most a high-risk request there, within that session's policy, never a start (no instance holds that entry).
- **Still possible**: a phisher getting you to sign in from their link and send them the address it ends on. Your phrase and the rule make it harder.

## When something goes wrong

| What you see | What to do |
|---|---|
| *turn on Bot Management Mode* | Turn it on ([above](#session-bots-made-for-you)), or wait up to 20 minutes |
| *no session bot was made* | Start again, tap *New session bot*, confirm |
| *was not started* | Open the session bot, tap *Start*, start the session again |
| *Telegram will not give @… a new token before 18:30* | Telegram limits how often a bot's token is replaced: start at that time, with another session bot (`cactus setup channel bots --add`), or now without the chat (`-s channel.type=`, with `remote.agent_permissions` `edits` or `all`) |
| *the companion's page is not hosted yet* | *Set up* with the sign-in ticked, or pair the companion |
| *is not this release's companion* | *Set up* again |
| *was changed outside cactus*, *was sent again since this computer last did*, *does not know which page it sent*, *is now at … not at …* | Pair again with a new key: *Mobile › Status › New key* (`cactus setup channel companion --new`) |
| *an address that is not CloudFront's* | *Clean up*, then *Set up* |
| *This request did not come from the computer this companion is paired with* | Pair again; unexpected, ignore it |
| *pair it again* when a session starts | A portal was added to your AWS config: pair again |
| *This Telegram keeps no data for Mini Apps* | Update Telegram |
| *That address is from another sign-in* | Use the address of the companion's last sign-in, or *Open the sign-in again* |
| *This sign-in has expired* | Over 15 minutes passed: tap *Sign in* again |

*How it works and why:* computer and instances poll Telegram, with no webhook or listener: [the mobile channel](design/remote.md#the-mobile-channel), [a local session's chat](design/remote.md#a-local-sessions-chat), [commands in the cactus chat](design/remote.md#commands-in-the-cactus-chat), [signing in on the mobile device](design/remote.md#signing-in-on-the-mobile-device), [its hosting](design/remote.md#its-hosting).
