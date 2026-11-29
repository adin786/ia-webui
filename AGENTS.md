# AGENTS.md

Contributions are welcome. Keep changes small and explain the problem they solve.

- Keep the app lightweight: one download worker, plain HTML/CSS/JS, and no
  database server or frontend build. Use the upstream `ia` CLI for downloads.
- Keep the Docker install path simple. Use TOML for new user-facing app settings
  and preserve compatibility with existing configuration.
- Design for narrow touch screens first. Use demo data in screenshots and tests.
- Preserve the auth boundary, URL validation, and safe file publication. Never
  use real credentials or download histories in tests or documentation.
- Before submitting, run `python3 -m unittest -v`, `node --check app.js`,
  `node --check login.js`, and `docker build -t ia-webui:test .`.
