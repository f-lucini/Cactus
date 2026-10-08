# Telegram

Cactus reaches you on Telegram:

- **Local sessions:** their notifications (`channel.notify`).
- **[Remote sessions](remote.md):** the agent's replies, your next instruction, permission requests, the session's commands.
- **Signing in to AWS from the phone**, for remote sessions (`remote.credentials: phone`): in the *companion*, a Telegram Mini App you host. See [the companion](#the-companion-signing-in-to-aws-from-the-phone) below.

## The bot and the pairing

1. In Telegram, open **@BotFather**, send `/newbot`, and choose a name and a username. It gives you the bot's token.
2. In the Web UI, go to *Settings › Phone*, paste the token and choose *Pair*. Open the link it shows on your phone and press *Start*. On a terminal: `cactus channel setup`.
3. Set `channel.type: telegram` and save. *Send a test message* (or `cactus channel test`) checks it.

From then on only your account, in its private chat with the bot, is read. The token and the pairing are kept in `~/.cactus/channel/`, never in the config file.

**The authenticator** is recommended for remote sessions. *Set it up* (or `cactus channel setup --totp`) shows a key for your authenticator app, kept once a code from the app matches. Then turn on `channel.totp`: a high-risk permission request is approved only with a code from the app.

| Setting | Default | |
|---|---|---|
| `channel.type` | none | `telegram`: on |
| `channel.notify` | `true` | Local sessions' notifications too |
| `channel.agent_replies` | `true` | Remote sessions: the agent's reply at each turn's end; `false`: only that it ended |
| `channel.totp` | `false` | High-risk requests approved only with an authenticator code |
| `channel.voice` | `false` | Voice messages to remote sessions, transcribed on the instance, sent after `/y` |
| `channel.companion` | none | The companion's link, `https://t.me/<bot>/<app>` |

What you can do from the chat during a remote session: [From your phone](remote.md#from-your-phone).

## The companion: signing in to AWS from the phone

With `remote.credentials: phone`, a remote session has no credentials of yours to begin with. When it starts, it asks you to sign in to AWS. It asks again later if your sign-in ends. You sign in on your phone, in the companion, the way `aws sso login` signs you in on a computer. The session then renews its access by itself while your sign-in lasts, and logs it out at its end.

**What you need:**

- Session profiles that sign in with IAM Identity Center (`sso_start_url`, or an `sso-session`), all on the same portal for one session.
- `qrencode` on your computer (`apt install qrencode`, `brew install qrencode`), to show the pairing code.
- Somewhere to host two static files over HTTPS.
- A second Telegram bot, used only for the companion.

### 1. Host the companion

The companion is the two files in [`companion/`](../companion/), `index.html` and `companion.js`. Put them on any static HTTPS host. There is no server code. The page loads Telegram's script and talks to AWS only (`oidc.<region>.amazonaws.com`).

- **GitHub Pages:** a repository of yours with the two files, Pages turned on.
- **Amazon S3 behind CloudFront**, in an account of yours: a private bucket with the two files, a distribution in front of it.
- **Your company's static hosting**, if it has some.

Whoever can change the page can change what it does with your sign-in. So host it where only you, or your team, can change it, and keep your own copy of the files rather than linking to someone else's.

### 2. Create the companion's bot and its Mini App

In **@BotFather**:

1. `/newbot`: a second bot, for example `acme_cactus_companion_bot`. Cactus never needs its token. Do not paste it anywhere.
2. `/newapp`: choose that bot, then give the title, the description, the photo (BotFather asks for a 640×360 image), the URL of your `index.html`, and a short name, for example `signin`.
3. BotFather answers with the link, for example `https://t.me/acme_cactus_companion_bot/signin`. Set it as `channel.companion` in *Settings › Phone*, and save.

Why a second bot: the session chat's bot token is on every remote instance, and whoever has a bot's token can make it open any page. Nobody uses the companion's bot token, so only you, from BotFather, decide which page it opens.

### 3. Pair it with your computer

1. Choose *Settings › Phone › Pair the companion* (on a terminal: `cactus channel companion`). It shows a QR code.
2. On your phone, open the companion's link and tap *Pair: scan the code on your computer*. Scan the code.
3. Check that the companion shows the same four groups as your computer.
4. Choose your phrase: a few words you will recognise. The companion shows it with every request, so a look-alike is easy to tell apart.

The code holds a key shared with this computer, so keep it to yourself: it is shown on your screen only and never goes through a chat. Pair again when you add an Identity Center portal (cactus tells you), or with *New key* (`--new-key`) if you think someone saw the code.

### 4. Sign in when a session asks

Set `remote.credentials: phone` (Settings › Remote: *From your phone*). When a remote session needs your sign-in, its chat gets *Open the companion:* and a link.

1. **Open the link.** The companion opens with your phrase. If it does not show your phrase, close it.
2. **Sign in to AWS.** Your access portal opens in the browser. Sign in as usual, and allow access for *cactus-companion*.
3. **Copy the address.** The browser ends on a page that cannot load: its address starts with `http://127.0.0.1`. Copy that address (long-press the address bar), go back to Telegram, paste it in the companion and choose *Continue*.
4. **Send the reply.** Choose *Copy*, then *Open the chat*. Paste the text (it starts with `cactus-signin:`) and send it. The session answers *Signed in* and deletes your message.

The session starts once you have signed in, or ends after 30 minutes without a sign-in. Its access is renewed by itself until your Identity Center sign-in ends (how long is your administrator's setting). The chat then asks again, and the agent goes on without AWS until you sign in.

In the chat:
- `/signin` gives the link again;
- `/revoke` logs the sign-in out and takes the session's AWS access away for good.

### Security: phishing, and what remains

**One rule, said by the bot.** It is said when the chat is paired, in `/help`, and with every sign-in request: cactus never asks you in the chat for a password, a sign-in code, or an MFA code of AWS or of your company, and never sends you a link to sign in to AWS. The only code you ever type in the chat is one from the *cactus* entry of your authenticator app, in `/approve`, for a request cactus has just shown you. A message asking for anything else is not cactus.

**Why this is safer than approving a sign-in code (device authorization).** With a device code, whoever *starts* the sign-in gets the token as soon as you approve it on the real AWS page. So a code sent to you by anyone, in any chat, can steal your access if you approve it, and the page cannot show you who started it. Here:

| | A sign-in code to approve | The companion |
|---|---|---|
| Who starts the sign-in | Whoever sent you the code, from anywhere | Your companion, on your phone, from a request only your computer can make |
| What a link in a message can do | Lead you to approve someone else's sign-in | Nothing: a request without your computer's key is refused, and the companion opens only your portal |
| Where the result goes | To whoever started it, as soon as you approve | To the page that started it: the code needs its secret (PKCE), and the page only seals it for your session |
| What you have to recognise | That this code is really yours (you cannot) | Your phrase, on a page you opened from your cactus chat |

**The risks, and what cactus does about them:**

| Risk | What protects you | What remains |
|---|---|---|
| A forged sign-in request (a link in a chat, an email) | Only a request made with your computer's key opens anything; the companion opens only the portal it was paired with | Nothing, unless someone also saw your pairing code (then *New key*) |
| A link to the AWS sign-in page, from anyone | The bot never sends one; pasted in the chat, such a link (or the address the sign-in ends on) is deleted at once, with a warning | Signing in from a link someone else gave you, outside cactus: the companion's rule is to sign in only from its own button |
| A look-alike companion (another bot's Mini App) | It cannot show your phrase: the pairing is in your phone's keychain, for the companion's bot only | Ignoring a missing phrase |
| Someone asks you for the address of the page that did not load | The companion says so: paste it there only. Your own sign-in's address is useless to anyone else (PKCE) | Giving it to someone whose own sign-in you made, after following their link |
| The reply pasted in the wrong chat | Sealed: only the session that asked can open it | Nothing |
| Someone signs in to your Telegram account on another device | The companion's pairing stays on your phone (Telegram's SecureStorage, the device's keychain, not Telegram's cloud) | They can read the chat, stop the session, and approve low-risk requests by button; high-risk ones need your authenticator (`channel.totp`) |
| The bot's token stolen (it is on every remote instance) | It cannot open the companion's page (another bot), and the reply it could read is sealed | It can write in the chat as cactus: hence the rule above, and your phrase |
| Someone else's sign-in fed to a session | The session checks the role credentials are the identity your profiles had on your computer; otherwise it logs the token out | Nothing |
| The page you host is changed | Only you choose where it is hosted (BotFather, your hosting); it loads Telegram's script and talks to AWS only | Whoever can change your hosting or Telegram's script can change the page: host it where only you can |
| The token on the instance | In memory, out of the container, logged out at the end and on `/revoke` | It reaches every account and role you have in that Identity Center, like the AWS CLI's, for as long as your sign-in lasts. Anyone who can reach the instance while it runs can read it: see [who can reach the instance](remote.md#who-can-reach-the-instance) |
| Your phone, unlocked, in someone else's hands | The companion still needs your sign-in to AWS (your password, your MFA) | Everything your phone is signed in to |

### When something goes wrong

| What you see | What to do |
|---|---|
| *This request did not come from the computer this companion is paired with* | Pair the companion again from your computer; and if you did not expect a request, ignore it. |
| *pair it again* when a session starts | A portal was added to your AWS config since the pairing: pair again. |
| *install qrencode* | Install it, then show the code again. |
| *Open this page from Telegram* | The page was opened in a browser: open the companion's link in Telegram. |
| *That address is from another sign-in* | Use the address of the page the companion opened last, or *Open the sign-in again*. |
| *This sign-in has expired* | More than 15 minutes passed: open the request again from the chat. |

## How it works

Why it is built this way: [the phone channel](design/remote.md#the-phone-channel) and [signing in from the phone](design/remote.md#signing-in-from-the-phone), in the design of remote sessions.
