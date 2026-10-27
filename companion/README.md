# The cactus companion

A Telegram Mini App that signs you in to AWS IAM Identity Center on your mobile device, for remote sessions with your own credentials (`remote.mobile_signin`). It does what `aws sso login` does on a computer, then seals the result for the one session that asked.

- `index.html`, `companion.js`: the whole app, no server code. `companion.py`'s `page()` makes them one file, the script inline and allowed by its hash in the page's content security policy: that file is what you host, and what your computer checks before it sends a button that opens it.
- It loads Telegram's script (`telegram.org`) and talks only to `oidc.<region>.amazonaws.com`.

Cactus hosts the page in the account of `remote.profile` (the `cactus-companion` stack: a private S3 bucket behind CloudFront), when *Set up* turns the mobile sign-in on or when you pair it with `cactus setup channel companion`: [docs/telegram.md](../docs/telegram.md#the-companion-signing-in-on-your-mobile-device).

The other side of its formats is `src/companion.py`; `tests/test_companion.py` and `tests/ui/test_companion_page.py` check that they agree.
