# The cactus companion

A Telegram Mini App that signs you in to AWS IAM Identity Center on your mobile device, for remote sessions with your own credentials (`remote.mobile_signin`). It does what `aws sso login` does on a computer, then seals the result for the one session that asked.

- `index.html`, `companion.js`: the whole app. Static files: no server code, no build step.
- They load Telegram's script (`telegram.org`) and talk only to `oidc.<region>.amazonaws.com`.

Host it with `cactus setup remote --companion` (or on any static HTTPS host), make it the Mini App of a second Telegram bot with BotFather (`/newapp`), and pair it with your computer: [docs/telegram.md](../docs/telegram.md#the-companion-signing-in-on-your-mobile-device).

The other side of its formats is `src/companion.py`; `tests/test_companion.py` and `tests/ui/test_companion_page.py` check that they agree.
