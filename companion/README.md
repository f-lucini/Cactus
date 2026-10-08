# The cactus companion

A Telegram Mini App that signs you in to AWS IAM Identity Center on your phone, for remote sessions with `remote.credentials: phone`. It does what `aws sso login` does on a computer, then seals the result for the one session that asked.

- `index.html`, `companion.js`: the whole app. Static files: no server code, no build step.
- They load Telegram's script (`telegram.org`) and talk only to `oidc.<region>.amazonaws.com`.

Host your own copy on any static HTTPS host, make it the Mini App of a second Telegram bot with BotFather (`/newapp`), and pair it with your computer: [docs/telegram.md](../docs/telegram.md#the-companion-signing-in-to-aws-from-the-phone).

The other side of its formats is `src/companion.py`; `tests/test_companion.py` and `tests/ui/test_companion_page.py` check that they agree.
