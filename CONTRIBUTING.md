# How to contribute

Bug reports, translations and code are welcome. For a larger change, open an issue first, so that we agree on it before
you spend time.

## Report a bug

Say which version you use, what you did, what you expected and what happened. Remove access tokens, usernames, ids and
message texts of real people from logs and screenshots. Security problems go through [SECURITY.md](SECURITY.md), not
through a public issue.

## Work on the code

You need Python 3.12+ and Node.js 20+.

```sh
python -m pip install -e '.[dev]'
python -m pytest -q
npm --prefix webui ci
npm --prefix webui run build
dmtrigger demo
```

- The server uses only the Python standard library. Please do not add runtime dependencies.
- A change in behaviour comes with a test.
- Texts in the panel exist in English and Russian. If you know only one of them, say so in the pull request.
- [webui/DESIGN.md](webui/DESIGN.md) describes how the panel looks and why.
- A person who asked to stop must never get another automated message, and an interrupted send must never be repeated.
  Changes that weaken this are not accepted.

## Licence of your contribution

DM Trigger is published under [AGPL-3.0](LICENSE) and is also offered under a commercial licence. By opening a pull request
you confirm that:

1. you wrote the change yourself or have the right to submit it;
2. it may be published under AGPL-3.0;
3. you give the maintainer of DM Trigger a permanent, worldwide, free, non-exclusive right to use, change and distribute it
   under other licences too, including commercial ones.

You keep the copyright to your work.
