# Security policy

## Supported versions

Security fixes are released for the **latest** Varden image (`zzabek/varden:latest`) and the `main` branch. Please update to the latest image before reporting – the problem may already be fixed.

## Reporting a vulnerability

**Please do not open a public issue for security problems.**

Report them privately through GitHub: go to the repository's **Security** tab and click **[Report a vulnerability](https://github.com/Varden-app/Varden/security/advisories/new)**. Only the maintainers can see the report.

Please include:

- what an attacker can do and what they need for it (e.g. a panel account, network access to the Minecraft port, nothing at all);
- steps to reproduce or a proof of concept;
- the Varden version and how it is deployed (Docker, reverse proxy, which ports are exposed);
- any idea you have for a fix.

## What happens next

- We confirm that we received the report and keep you updated while we investigate.
- When the issue is confirmed, we prepare a fix and publish a new image. Please give us reasonable time to release the fix before you disclose the issue publicly.
- With your permission, we credit you in the release notes and the security advisory.

## Scope

In scope: the Varden panel (backend, frontend), the built-in Minecraft/voice proxy, the login lobby integration and the Docker image.

Out of scope: vulnerabilities in third-party software Varden downloads (Minecraft servers, plugins, mods, Geyser, PicoLimbo) – please report those to their authors – and problems that require an already compromised host or administrator account.

For hardening tips (HTTPS, trusted proxies, open ports) see [docs/installation.md](docs/installation.md) and the security notes in [docs/architecture.md](docs/architecture.md#security).
