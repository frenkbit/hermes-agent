# Hermes deployment

This independent branch contains only deployment metadata. The upstream-tracking
`main` branch and release-pinned `production` branch remain unchanged.

- `docker-compose.yml` runs the gateway with the verified fork build and
  publishes the Webapp only on host loopback (`127.0.0.1:9120`). No Webapp
  port is exposed publicly.
- `release.json` pins the exact production source. The build refuses an
  incorrect production ref and verifies the architecture, install stamp and CLI
  before publishing to GHCR. No server credentials are used.
- Building starts on a commit to the deployment branch affecting the release
  lock, Compose or workflow. The output is tagged by full source SHA, and the
  immutable registry digest is printed in the workflow summary.
- Once an approved GHCR digest exists, set HERMES_IMAGE to
  `ghcr.io/frenkbit/hermes-agent@sha256:...` at deployment time. Use the existing
  data directory and keep all credentials and runtime configuration there,
  never in Git. Pull and adoption of the running container require a separate
  controlled rollout (the existing container was originally created with
  docker run, not Compose).
- Standard GitHub-hosted Linux runner, amd64 only. No VPS build, SSH access,
  self-hosted runner, deployment automation, or additional services are required.

## Controlled VPS rollout

The `deploy.py` utility pulls only the digest recovered from a successful
GitHub Actions build whose release lock matches the current production commit.
Use `python3 deploy.py --run-id RUN_ID` for a no-change preflight. Use
`--apply` only after explicitly approving the run. The guard keeps the existing
container untouched until publication and disk checks pass. An initial rollout
preserves the old container in a stopped rollback slot, retains the old image,
and creates a private local data backup before starting the Compose service.
It does not delete images or volumes, install a timer, or require SSH access
from GitHub. Authentication to private GHCR packages must be configured locally
through an approved package-read credential; do not put tokens in Git.

Successful rollout writes a local, non-versioned `.env` with the deployed image digest
so subsequent Compose commands keep the verified image. Hermes credentials
remain in the protected data directory.

## HTTPS Webapp with local MFA

The Hermes Webapp is served at `https://hermes.nacchia.it` by host nginx
using a Let's Encrypt certificate renewed by Certbot. Both Hermes (9120)
and Authelia (9091) publish only to host loopback. `nginx-hermes.nacchia.it.conf`
is the deployed vhost (certificate files must already exist).

Authelia 4.39.28 is pinned by digest in Compose and provides the only Hermes
OIDC sign-in method. The client `hermes-webapp` requires S256 PKCE and
`two_factor` authorization; its only redirect URI is the Hermes callback.
The local identity store has a single owner `admin`, and its TOTP credential
must be enrolled in an authenticator app. No Nous account is required.

The runtime Authelia config, user database, signing key, encryption keys,
SQLite database, and enrollment materials remain private on the VPS. The
configuration example contains placeholders and is not directly runnable.
Provide the real config and user database in `/opt/hermes-agent/auth`,
owned by UID/GID 10001, with restrictive permissions. The private root-only
files in the deployment directory contain initial login/enrollment material.
Back up the identity directory and Hermes data separately, and do not add
any credentials, tokens, private keys or TOTP seeds to Git.

Runtime Hermes settings in `/opt/data/config.yaml`: enabled webapp,
`host: 0.0.0.0`, port 9120, public URL `https://hermes.nacchia.it`, and
`dashboard.oauth.provider: self-hosted` with issuer
`https://hermes.nacchia.it/authelia`, client ID `hermes-webapp`, scopes
`openid profile email`. Only the host bridge gateway IP is a trusted proxy;
password-only and session-token providers are disabled. Keep the public
proxy closed until checking `auth_required: true` and exactly
`auth_providers: [self-hosted]` in `/api/status`.
