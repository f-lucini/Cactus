# Telegram

*Experimental.* Cactus reaches you on your mobile device, in Telegram:

- **Local sessions:** their notifications (`channel.notify`).
- **[Remote sessions](remote.md):** the agent's replies, your next instruction, permission requests, the session's commands; and, before your credentials end, a sign-in to AWS in the companion, a Telegram Mini App of your own.

## The bot and the pairing

1. In Telegram, open **@BotFather**, send `/newbot`, and choose a name and a username. It gives you the bot's token.
2. In the Web UI, go to *Settings › Mobile*, paste the token and choose *Pair*. Open the link it shows on your mobile device and press *Start*. On a terminal: `cactus channel setup`.
3. Set `channel.type: telegram` and save. *Send a test message* (or `cactus channel test`) checks it.

From then on only your account, in its private chat with the bot, is read. The token and the pairing are kept in `~/.cactus/channel/`, never in the config file.

**The authenticator** is recommended for remote sessions. *Set it up* (or `cactus channel setup --totp`) shows a QR code and a key for your authenticator app, kept once a code from the app matches. From then on a high-risk permission request is approved only with a code from the app (`channel.totp: false` turns it off). The QR code needs `qrencode` on your computer: `./install.sh` installs it (or `apt install qrencode`, `brew install qrencode`); without it, type the key in the app.

| Setting | Default | |
|---|---|---|
| `channel.type` | none | `telegram`: on |
| `channel.notify` | `true` | Local sessions' notifications too |
| `channel.agent_replies` | `true` | Remote sessions: the agent's reply at each turn's end; `false`: only that it ended |
| `channel.totp` | on once an authenticator is set up | High-risk requests approved only with an authenticator code |
| `channel.voice` | `false` | Voice messages to remote sessions, transcribed on the instance, sent after `/y` |
| `channel.companion` | none | The companion's link, `https://t.me/<bot>/<app>` |

What you can do from the chat during a remote session: [From your mobile device](remote.md#from-your-mobile-device).

## The companion: signing in on your mobile device

A remote session with your credentials has them until your profiles' session ends. With the companion, it asks you, about 20 minutes before, to sign in to AWS on your mobile device, the way `aws sso login` signs you in on a computer. The session then renews its access by itself while that sign-in lasts, and logs it out at its end. It is off by default: turn on `remote.mobile_signin` (Settings › Remote) once the companion is set up. Signing in before a session starts, with a long enough session duration, is the safer way: [why](remote.md#the-sessions-aws-credentials).

**What you need:**

- Session profiles that sign in with IAM Identity Center (`sso_start_url`, or an `sso-session`), all on one portal for a session.
- `qrencode` on your computer, to show the pairing code (`./install.sh` installs it).
- A second Telegram bot, used only for the companion.

### 1. Host it

```bash
cactus setup remote --companion
```

This puts the companion's two files ([`companion/`](../companion/)) in a private S3 bucket of the `remote.profile` account, read only by a CloudFront distribution that serves them over HTTPS, and prints their address. Running it again sends the files again.

Why an address on the internet: Telegram opens a Mini App from an HTTPS address, never from files on the device. Anyone who opens your companion's bot can load the page, and that is harmless: it holds no secret, and its pairing lives on your device only. What matters is who can change it, so it is hosted in your own account, with every version of its files kept. Any other static HTTPS host works too, under the same rule.

### 2. Make it a Mini App

In **@BotFather**:

1. `/newbot`: a second bot, for example `acme_cactus_companion_bot`. Cactus never needs its token: keep it to yourself.
2. `/newapp`: choose that bot, then give the title, the description, the photo (BotFather asks for a 640×360 image), the companion's address, and a short name, for example `signin`.
3. BotFather answers with the link, for example `https://t.me/acme_cactus_companion_bot/signin`. Set it as `channel.companion` in *Settings › Mobile*, and save.

The companion is a second bot's Mini App because the chat's bot token is on every remote instance, and whoever has a bot's token can make it open any page. Nobody uses the companion bot's token, so only you, in BotFather, decide which page it opens.

### 3. Pair it with your computer

1. Choose *Settings › Mobile › Pair the companion* (on a terminal: `cactus channel companion`). It shows a QR code.
2. On your mobile device, open the companion's link and tap *Pair: scan the code on your computer*. Scan the code.
3. Check that the companion shows the same four groups as your computer.
4. Choose your phrase: a few words you will recognise. The companion shows it with every request, so a look-alike is easy to tell apart.

The code holds a key shared with this computer: it is shown on your screen only and never goes through a chat. Pair again when you add an Identity Center portal (cactus tells you), or with *New key* (`--new-key`) if you think someone saw the code.

### 4. Sign in when a session asks

The session's chat gets *Open the companion:* and a link (`/signin` sends it again).

1. **Open the link.** The companion opens with your phrase. If it does not show your phrase, close it.
2. **Sign in to AWS.** Your access portal opens in the browser. Sign in as usual, and allow access for *cactus-companion*.
3. **Copy the address.** The browser ends on a page that cannot load: its address starts with `http://127.0.0.1`. Copy it (long-press the address bar), go back to Telegram, paste it in the companion and choose *Continue*.
4. **Send the reply.** Choose *Copy*, then *Open the chat*. Paste the text (it starts with `cactus-signin:`) and send it. The session answers *Signed in* and deletes your message.

The session's access is then renewed until your Identity Center sign-in ends (how long is your administrator's setting). The chat then asks again, and the agent goes on without AWS until you sign in. `/revoke` logs the sign-in out and takes the session's AWS access away for good.

### Security: phishing, and what remains

**One rule, said by the bot** when the chat is paired, in `/help`, and with every sign-in request: cactus never asks you in the chat for a password, a sign-in code, or an MFA code of AWS or of your company, and never sends you a link to sign in to AWS. The only code you ever type in the chat is one from the *cactus* entry of your authenticator app, in `/approve`, for a request cactus has just shown you. A message asking for anything else is not cactus.

**Safer than approving a sign-in code.** With a sign-in code (device authorization), whoever *starts* the sign-in gets the token as soon as you approve it on the real AWS page: a code sent to you by anyone can steal your access, and the page cannot show who started it. With the companion:

| | A sign-in code to approve | The companion |
|---|---|---|
| Who starts the sign-in | Whoever sent you the code | Your companion, on your device, from a request only your computer can make |
| What a link in a message can do | Lead you to approve someone else's sign-in | Nothing: a request without your computer's key is refused, and only your portal is opened |
| Where the result goes | To whoever started it | To the page that started it (the code needs its PKCE secret), sealed for your session |
| What you recognise | Nothing: the code could be anyone's | Your phrase, on a page you opened from your cactus chat |

**The risks:**

| Risk | What protects you | What remains |
|---|---|---|
| A forged sign-in request (a link in a chat, an email) | Only a request made with your computer's key opens anything | Nothing, unless someone also saw your pairing code (then *New key*) |
| A link to the AWS sign-in page, from anyone | The bot never sends one; pasted in the chat, it is deleted at once, with a warning, as is the address a sign-in ends on | Signing in from a link someone gave you outside cactus |
| A look-alike companion (another bot's Mini App) | It cannot show your phrase: the pairing is in your device's keychain, for the companion's bot only | Ignoring a missing phrase |
| Someone asks for the address of the page that did not load | The companion says it goes there only. Your own sign-in's address is useless to anyone else (PKCE) | Giving it away after signing in from someone else's link |
| The reply pasted in the wrong chat | Sealed: only the session that asked can open it | Nothing |
| Your Telegram account used from another device | The companion's pairing stays on your device (not in Telegram's cloud) | They can read the chat, stop the session, approve low-risk requests by button; high-risk ones need your authenticator (`channel.totp`) |
| The chat bot's token stolen (it is on every remote instance) | It cannot open the companion (another bot), and the replies it could read are sealed | It can write in the chat as cactus: hence the rule above, and your phrase |
| Someone else's sign-in fed to a session | The session checks it gives the identity your profiles had on your computer; otherwise it logs it out | Nothing |
| The companion's page changed | It is hosted in your own account, every version kept | Whoever can change your hosting, or Telegram's script, can change the page |
| The token on the instance | In memory, out of the container, logged out at the end and on `/revoke`; only your computer's key opens the instance ([who can do what](remote.md#who-can-do-what)) | It reaches every account and role you have in that Identity Center, like the AWS CLI's, for as long as your sign-in lasts |
| Your device, unlocked, in someone else's hands | The companion still needs your sign-in to AWS (your password, your MFA) | Everything your device is signed in to |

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

Why it is built this way: [the mobile channel](design/remote.md#the-mobile-channel) and [signing in on the mobile device](design/remote.md#signing-in-on-the-mobile-device), in the design of remote sessions.
