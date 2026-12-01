# Contributing to Varden

Thanks for helping make Varden better! This page explains how to report a bug, suggest a feature and send changes as a pull request.

- [Reporting a bug](#reporting-a-bug)
- [Suggesting a feature](#suggesting-a-feature)
- [Security issues](#security-issues)
- [Sending a pull request](#sending-a-pull-request)
- [Development setup](#development-setup)
- [Code guidelines](#code-guidelines)
- [License of contributions](#license-of-contributions)

## Reporting a bug

1. **Search first.** Look through [open and closed issues](https://github.com/Varden-app/Varden/issues?q=is%3Aissue) – your problem may already be known or fixed in a newer image. Update to the latest image (`docker compose pull && docker compose up -d`) and check again.
2. **Open a new issue** with the **Bug report** template: [New issue](https://github.com/Varden-app/Varden/issues/new/choose).
3. **Fill in everything the template asks for.** A good report contains:
   - the Varden version (bottom of the sidebar, e.g. `v1.0.0`) and the image tag you run;
   - how you run it (Docker Compose, `docker run`, Dockge/Portainer, local development) and the host system (e.g. Ubuntu 24.04, x86_64);
   - the server engine and Minecraft version involved (e.g. Paper 26.3), and whether Bedrock, voice chat or player login are enabled;
   - **exact steps to reproduce**, what you expected and what happened instead;
   - logs: the panel log (`docker logs varden --tail 200`) and, for game server problems, the server console from the panel. Screenshots help for UI problems.
4. **Remove secrets before posting.** Logs and config files can contain your CurseForge API key, S3/WebDAV credentials, session tokens, player IP addresses or `saved-refresh-tokens.json` contents. Replace them with `***`.

One problem per issue, please – it keeps the discussion focused and lets us close issues as fixes land.

## Suggesting a feature

Open an issue with the **Feature request** template. Describe the problem you want to solve first, then the solution you have in mind – we may find a simpler way to get you there. If you would like to build it yourself, say so in the issue before you start, so we can agree on the approach and avoid duplicate work.

## Security issues

**Do not report vulnerabilities in public issues.** Follow [SECURITY.md](SECURITY.md) to report them privately.

## Sending a pull request

1. **Open or find an issue first** for anything bigger than a small fix (a typo, a one-line bug fix or a missing translation can go straight to a PR).
2. **Fork** the repository and create a branch from `main` with a descriptive name, e.g. `fix/backup-restore-webdav` or `feature/discord-webhooks`.
3. **Keep the change focused.** One fix or feature per pull request; unrelated clean-ups go into a separate PR.
4. **Test your change:**
   - backend: `cd backend && python -m pytest` – add or update tests for the behaviour you changed;
   - frontend: `cd frontend && npm run build` must finish without errors;
   - try the change in a running panel (see [Development setup](#development-setup)); for Docker-related changes build the image with `docker build -t varden:dev .`.
5. **Update translations and docs.** Interface texts are written in Polish in the code (`$t('…')`) and translated in `frontend/src/locales/en.js` – add the English version of every new string. Update `README.md` or `docs/` when you change how something works.
6. **Write clear commit messages** – a short summary line in the imperative (e.g. `Fix WebDAV restore of large backups`), plus details in the body when the reason is not obvious.
7. **Open the pull request** against `main` and fill in the template: what changed, why, how you tested it, and screenshots for UI changes. Link the issue with `Fixes #123`.
8. **Respond to review.** Maintainers may ask for changes; push them to the same branch. Keep the PR up to date with `main` when asked. Once approved, a maintainer merges it.

Draft pull requests are welcome if you want early feedback.

## Development setup

You need Python 3.12, Node.js 22 and – only for the proxy – a Rust toolchain. Full instructions are in [docs/architecture.md](docs/architecture.md#local-development):

```bash
# backend
cd backend && python -m venv .venv && . .venv/bin/activate && pip install -r requirements.txt
VARDEN_DATA=./data VARDEN_PROXY_PORT=25599 VARDEN_VOICE_PORT=24499 VARDEN_BEDROCK_PORT=19199 uvicorn app.main:app --reload --port 8080

# frontend (proxies /api to :8080, hot reload)
cd frontend && npm install && npm run dev
```

On the first start the panel opens the setup wizard, where you create a local administrator account.

## Code guidelines

- **Follow the style of the code around you** – naming, structure and comments. Prefer small, readable functions over clever ones.
- **Backend:** Python 3.12 with type hints, `async` for I/O, no blocking calls on the event loop (use `asyncio.to_thread`). Validate every path and archive member against directory traversal, like the existing file and backup code does.
- **Frontend:** Vue 3 with `<script setup>`, the existing design system in `frontend/src/styles/main.css` and its CSS variables (no hard-coded colours, no UI frameworks, no external CDNs).
- **Downloads** of engines, plugins and mods always come from official sources (Modrinth first). Never commit third-party binaries or source code to this repository.
- **Never change files a player uploaded by hand** – the panel only updates what it installed itself.

## License of contributions

Varden is licensed under the [Apache License 2.0](LICENSE). By submitting a pull request you agree that your contribution is licensed under the same license. Keep the [NOTICE](NOTICE) file intact.
