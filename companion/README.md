# The cactus companion

A Telegram Mini App that signs you in to AWS IAM Identity Center on your mobile device, for remote sessions with your own credentials (`remote.mobile_signin`). It does what `aws sso login` does on a computer, then seals the result for the one session that asked.

- `index.html`, `companion.js`: the whole app, no server code. `companion.py`'s `page()` makes them one file, the script inline and allowed by its hash in the page's content security policy: that file is what you host, and what your computer checks before it sends a button that opens it.
- It loads Telegram's script (`telegram.org`) and talks only to `oidc.<region>.amazonaws.com`.

Get the page with `cactus channel companion --page`, host it on Telegram Serverless (a bot of its own, *Mini App Files*), set its address as `channel.companion`, and pair it from your cactus chat: [docs/telegram.md](../docs/telegram.md#the-companion-signing-in-on-your-mobile-device).

The other side of its formats is `src/companion.py`; `tests/test_companion.py` and `tests/ui/test_companion_page.py` check that they agree.
