# Telegram

*Experimental.* Cactus reaches you on your mobile device, in Telegram:

- **Local sessions:** their notifications (`channel.notify`).
- **[Remote sessions](remote.md):** the agent's replies, your next instruction, permission requests, the session's commands — each session in a chat of its own — and, before your credentials end, a sign-in to AWS in the companion.

You make **one bot**, once. Cactus makes any others it needs.

## Set up, once

1. In Telegram, open **@BotFather**, send `/newbot`, choose a name and username, and copy the token.
2. In the Web UI, *Settings › Mobile*: paste the token, choose *Pair*, open the link on your mobile device and tap *Start*. On a terminal: `cactus channel setup`.
3. Set `channel.type: telegram` and save. *Send a test message* (or `cactus channel test`) checks it.

Only your account, in its private chat with the bot, is ever read. The token and the pairing stay in `~/.cactus/channel/` (0600), never in the config file.

| Setting | Default | |
|---|---|---|
| `channel.type` | none | `telegram`: on |
| `channel.notify` | `true` | Local sessions' notifications too |
| `channel.agent_replies` | `true` | Remote sessions: the agent's reply at each turn's end; `false`: only that it ended |
| `channel.totp` | on once an authenticator is set up | High-risk requests approved only with an authenticator code |
| `channel.voice` | `false` | Voice messages to remote sessions, transcribed on the instance, sent after `/y` |

**The authenticator** (recommended for remote sessions). *Set it up* (or `cactus channel setup --totp`) shows a QR code and a key for your authenticator app, kept once a code from the app matches. From then on a high-risk request is approved only with a code from the app (`channel.totp: false` turns it off). The QR needs `qrencode` (`./install.sh`, or `apt install qrencode` / `brew install qrencode`); without it, type the key.

What you can do from a session's chat: [From your mobile device](remote.md#from-your-mobile-device).

## Session bots, made for you

Each remote session talks to you in a chat of its own, so sessions never mix. The bot for each is made by your cactus bot — you don't make it in BotFather.

**Once:** turn on **Bot Management Mode** for your cactus bot — in @BotFather's Mini App (the *Open* button in its chat), choose the bot, *Bot Settings*, *Bot Management Mode*. Telegram can take up to about 20 minutes to apply it; cactus tells you if a session starts before then.

**Then, automatically:** the first remote session that needs a bot puts a *New session bot* button in your cactus chat — tap it, check the name, confirm; cactus does the rest. Later sessions reuse it; a second session running at the same time gets a second bot, the same way. Each gets a fresh token at the session's start, which stops working once the work is back, and answers only you.

**Removing them.** The Bot API cannot delete a bot, so *Settings › Mobile › Give them up* (or `cactus channel bots --remove`) gives up every session bot no open session uses: its token is replaced, cactus's name and menu are taken off, and it is forgotten. Delete the bots themselves in @BotFather (`/deletebot`); kept, they cost nothing. `cactus channel bots` lists them.

## The companion: signing in on your mobile device

A remote session with your credentials has them until your profiles' session ends. With the companion it asks you, about 20 minutes before, to sign in to AWS on your mobile device — the way `aws sso login` does on a computer — and renews its access while that sign-in lasts. It is off by default (`remote.mobile_signin`); signing in before the start, with a long enough session, is the safer way: [why](remote.md#the-sessions-aws-credentials).

The companion is your cactus bot's Mini App: a page it opens in Telegram, and only from your cactus chat.

**What you need:** session profiles that sign in with IAM Identity Center (`sso_start_url`, or an `sso-session`), all on one portal for a session; `qrencode` on your computer.

1. **Host its page.** *Settings › Remote › Set up*, with *Sign in on your mobile device* ticked, hosts it in the account of `remote.profile` (a private S3 bucket behind CloudFront; cents a month at most). Pairing it (next step) also hosts it if Set up did not. Cactus keeps the page to this release and checks it before every button that opens it.
2. **Pair it.** *Settings › Mobile › Pair the companion* (or `cactus channel companion`) shows a QR code and puts a *Pair* button and a *Companion* menu button in your cactus chat. On your device, tap *Pair*, scan the code, check the four groups match, and choose a phrase you will recognise. The code holds a key shared with your computer; it is shown on your screen only, never in a chat. Pair again when you add an Identity Center portal (cactus says so), or with *New key* if you think someone saw the code.
3. **Sign in when asked.** When a session needs it, tap *Sign in* under its message in your cactus chat. The companion opens with your phrase (no phrase: close it). Sign in to AWS and allow *cactus-companion*; the browser ends on a page that cannot load — copy its address (long-press the address bar), paste it in the companion, *Continue*. Then *Copy*, *Open the session's chat*, paste (`cactus-signin:...`) and send. The session answers *Signed in* and deletes your message.

No *Sign in* button? Open *Companion* from your cactus chat's menu and paste the request the session's chat gives as text.

## One rule against phishing

The bot says it at pairing, in `/help`, and with every sign-in request: **cactus never asks you in the chat for a password, a sign-in code, or an MFA code, and never sends you a link to sign in to AWS.** The only code you ever type in the chat is one from the *cactus* entry of your authenticator app, for a request cactus just showed you. AWS sign-ins happen only in your companion, which shows your phrase. A message asking for anything else is not cactus. A sign-in address or an AWS sign-in link pasted into a chat is deleted at once, with a warning.

Why this is safer than approving a sign-in code, and the risks that remain: [signing in on the mobile device](design/remote.md#signing-in-on-the-mobile-device).

## When something goes wrong

| What you see | What to do |
|---|---|
| *turn on Bot Management Mode* | Turn it on in @BotFather's Mini App (above). Just did? Wait up to ~20 minutes and start again. |
| *no session bot was made* | Start the session again and tap *New session bot*, then confirm. |
| *was not started* | Open the session bot in Telegram, tap *Start*, and start the session again. |
| *the companion's page is not hosted yet* | *Set up* (Settings › Remote, Sign in ticked), or pair the companion, which hosts it. |
| *is not this release's companion* | *Set up* again: it sends this release's page. |
| *This request did not come from the computer this companion is paired with* | Pair the companion again; if you did not expect a request, ignore it. |
| *pair it again* when a session starts | A portal was added to your AWS config since the pairing: pair again. |
| *This Telegram keeps no data for Mini Apps* | Update Telegram: the companion keeps its pairing in the storage Telegram gives your cactus bot. |
| *That address is from another sign-in* | Use the address of the page the companion opened last, or *Open the sign-in again*. |
| *This sign-in has expired* | More than 15 minutes passed: tap *Sign in* again. |

## How it works

Why it is built this way: [the mobile channel](design/remote.md#the-mobile-channel) and [signing in on the mobile device](design/remote.md#signing-in-on-the-mobile-device).
