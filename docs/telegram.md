# Telegram

*Experimental.* Cactus reaches you in Telegram, on your mobile device:

- **Local sessions:** their notifications (`channel.notify`).
- **[Remote sessions](remote.md):** the agent's replies, your instructions, permission requests and commands, in a chat per session; and AWS sign-ins in the companion.
- **Your computer, from afar** (`channel.commands`): resume, continue and start sessions from your [cactus chat](#commands-in-your-cactus-chat).

You make **one bot**, once. Cactus makes the others.

<img src="images/session-chat-android.png" alt="A remote session's chat on a phone: the agent's reply, a tool-call request, and Allow / Always / Deny buttons" width="340">

## Setting up the bot

1. In Telegram, open **@BotFather**, send `/newbot`, choose a name and username, and copy the token.
2. *Mobile › Status*: paste the token, *Pair*, open the link on your device and tap *Start* (or `cactus channel setup`).
3. Set `channel.type: telegram`. *Send a test message* (`cactus channel test`) checks it.

The token and pairing stay in `~/.cactus/channel/` (0600), never in the config file.

| Setting | Default | What it does |
|---|---|---|
| `channel.type` | none | `telegram`: on |
| `channel.notify` | `true` | Local sessions' notifications too; waiting requests in one message (*N permission requests are waiting*) |
| `channel.agent_replies` | `true` | The agent's reply at each turn's end; `false`: only that it ended |
| `channel.totp` | on once an authenticator is set up | High-risk requests need an authenticator code. Off, or with no authenticator, they cannot be approved from the phone at all |
| `channel.voice` | `false` | Voice messages to remote sessions, transcribed on the instance, sent after `/y` |
| `channel.commands` | `false` | Your cactus chat takes [commands](#commands-in-your-cactus-chat) |

![Mobile › Status: pairing Telegram, the authenticator and the companion; the bar above holds what reaches the phone](images/mobile-status.png)

**The authenticator** (recommended): *Set it up* (`cactus channel setup --totp`) shows a QR code and key for your app, kept once a code matches. The QR needs `qrencode` (`./install.sh`, `apt` or `brew`); without it, type the key.

The session chat's commands: [Following it on Telegram](remote.md#following-it-on-telegram).

## Commands in your cactus chat

With `channel.commands` (*Mobile*, in the bar), your cactus chat (the bot you made) is a remote control for this computer:

| Command | What it does |
|---|---|
| `/sessions` | Local sessions waiting at their agent's [usage limit](agents-and-editors.md#when-the-agent-reaches-its-usage-limit) (`L1`…), with *resume then*, *resume now* or *cancel resume*; remote sessions with work on their instance (`R1`…), with *continue* |
| `/resume L1 [HH:MM \| +2h \| now]` | Resume local session `L1`'s agent then, or the editor's CLI in its container; no code needed |
| `/continue R1 [HH:MM \| +2h] [task]` | [Continue](remote.md#continuing-a-session-on-its-instance) a remote session on its instance, now or at that time |
| `/new [template] task` | A remote session on a [new folder](remote.md#on-a-new-folder), from a template (default `remote.template`); its work comes to `remote.folders` when you bring it back |
| `/schedule`, `/cancel <job>` | What is scheduled, and cancel it |
| `/help` | The commands |

- **Starting an instance** (`/continue`, `/new`) costs money and sends it your AWS credentials, so the chat shows the plan and waits for a code from your [authenticator](#setting-up-the-bot): reply to the plan's message with it, within 10 minutes. Without an authenticator, it is refused. Five wrong codes, and that cactus process takes no more.
- **The plan is your settings'**, as a start on the computer: the chat picks a session, a template and a task, never profiles, policies or permissions.
- **Resuming a local session** needs no code: it already runs, and its agent gets `resume.message`.
- **Read only while your computer runs cactus:** `cactus-ui`'s server or `cactus schedule run`, one of them per computer. Off or asleep, the chat waits.

## Session bots, made for you

Each remote session has a bot of its own, made by your cactus bot, so sessions never mix.

1. **Once:** turn on **Bot Management Mode** for your cactus bot: @BotFather's Mini App (*Open* in its chat), the bot, *Bot Settings*, *Bot Management Mode*. Telegram can take about 20 minutes to apply it.
2. **When a session needs a bot,** tap *New session bot* in your cactus chat, check the name and confirm. Later sessions reuse it; sessions at the same time get one each, up to ten bots.

Each bot gets a new token at its session's start, dead once the work is back, and answers only you.

**Removing them:** *Mobile › Status › Give them up* (`cactus channel bots --remove`) re-keys every unused session bot, takes cactus's name and menu off, and forgets it. The Bot API cannot delete bots: do it in @BotFather (`/deletebot`), or keep them, free. `cactus channel bots` lists them.

## The companion: signing in on your mobile device

With `remote.mobile_signin` (off by default: [its risk](remote.md#your-credentials-the-role-the-mobile-sign-in)), a remote session asks you, about 20 minutes before your credentials end, to sign in to AWS on your device, as `aws sso login` does. The companion is your cactus bot's Mini App, opened only from your cactus chat.

**You need** session profiles that sign in with IAM Identity Center (`sso_start_url` or an `sso-session`), on one portal per session, and `qrencode`.

1. **Host its page:** *Remote › Configure › Set up…* with *Sign in on your mobile device* ticked. Pairing also does it.
2. **Pair it:** *Mobile › Status › Pair the companion* (`cactus channel companion`) shows a QR code, and puts *Pair* and a *Companion* menu button in your cactus chat. Tap *Pair*, scan, check the four groups match, and choose a phrase you will recognise.
3. **Sign in when asked:** tap *Sign in* under the session's message in your cactus chat. The companion opens with your phrase (no phrase: close it). Sign in to AWS and allow *cactus-companion*.
4. **Send the reply:** the browser ends on a page that cannot load. Long-press the address bar and copy its address. Paste it into the companion and tap *Continue*, then *Copy*. Tap *Open the session's chat*, paste the reply (`cactus-signin:...`) and send it. The session answers *Signed in*.

- **The QR code** holds a key shared with your computer, shown on your screen only. Pair again when you add a portal, or with *New key* if someone saw it.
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

In your `remote.profile` account, stack **`cactus-companion`**: a private S3 bucket (every version kept) that only CloudFront reads, at an address like `https://d111abcdef.cloudfront.net/`. It holds no secret.

- **Checked:** before every button that opens it, your computer checks the page is the one it sent. After an update of cactus, the next session start sends the new one.
- **Changed outside cactus,** it opens no button: pair again with a new key (*Mobile › Status › New key*, `cactus channel companion --new-key`), since the change may have read your pairing.
- **Sent again from another computer** sharing `remote.profile` (its update or new key): no button either, since this computer cannot tell what was served in between. Pair again with a new key here.
- **A new key** records the page only once the key is made: if the pairing fails half-way, the next check asks for a new key again.
- **Between the check and the opening** (the *Companion* menu button, a *Sign in* tapped later), only someone allowed to change its bucket or distribution could change it; the agent's sessions cannot.
- **Cost:** CloudFront's free tier, and cents a month for the bucket. The first deployment takes a few minutes.
- **Removed** by *Clean up* (`cactus setup remote --cleanup`), once no open session may ask for a sign-in.

![cactus channel companion: hosting the page, then the QR code and fingerprint to scan](images/companion-pairing-terminal.png)

Why this hosting: [Its hosting](design/remote.md#its-hosting).

## Security

### One rule against phishing

The bot says it at pairing, in `/help`, and with every sign-in request: **cactus never asks you in the chat for a password, a sign-in code or an MFA code, and never sends a link to sign in to AWS.** The only code you type in the chat is one from your authenticator's *cactus* entry, for a request cactus just showed. AWS sign-ins happen only in your companion, which shows your phrase. Anything else is not cactus. A sign-in address or AWS sign-in link pasted into a chat is deleted at once, with a warning.

### What else to know

- **Not end-to-end encrypted:** Telegram keeps bot chats; `channel.agent_replies: false` keeps the agent's words out.
- **Only you are read,** in your private chat with each bot.
- **Tokens:** your cactus bot's stays on your computer; an instance gets only its session bot's, worth that chat.
- **Whoever holds your chat** can answer the agent and approve low-risk requests. High-risk ones need your authenticator code, and five wrong codes end that. Any message carrying a code is deleted.
- **With `channel.commands`,** whoever holds your cactus chat can also list your sessions and resume a local one's agent. Starting an instance needs your authenticator code.
- **Still possible:** a phisher getting you to sign in from their link and send them the address it ends on. Your phrase and the rule make it harder.

## When something goes wrong

| What you see | What to do |
|---|---|
| *turn on Bot Management Mode* | Turn it on ([above](#session-bots-made-for-you)), or wait up to 20 minutes. |
| *no session bot was made* | Start again, tap *New session bot*, confirm. |
| *was not started* | Open the session bot, tap *Start*, start the session again. |
| *the companion's page is not hosted yet* | *Set up* with the sign-in ticked, or pair the companion. |
| *is not this release's companion* | *Set up* again. |
| *was changed outside cactus*, *was sent again since this computer last did*, *does not know which page it sent*, *is now at … not at …* | Pair again with a new key: *Mobile › Status › New key* (`cactus channel companion --new-key`). |
| *an address that is not CloudFront's* | *Clean up*, then *Set up*. |
| *This request did not come from the computer this companion is paired with* | Pair again; unexpected, ignore it. |
| *pair it again* when a session starts | A portal was added to your AWS config: pair again. |
| *This Telegram keeps no data for Mini Apps* | Update Telegram. |
| *That address is from another sign-in* | Use the address of the companion's last sign-in, or *Open the sign-in again*. |
| *This sign-in has expired* | Over 15 minutes passed: tap *Sign in* again. |

## How it works

Computer and instances poll Telegram: no webhook or listener. [The mobile channel](design/remote.md#the-mobile-channel), [Commands in the cactus chat](design/remote.md#commands-in-the-cactus-chat), [Signing in on the mobile device](design/remote.md#signing-in-on-the-mobile-device).
