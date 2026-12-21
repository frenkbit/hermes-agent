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

## Private Webapp access

The runtime config in `/opt/data/config.yaml` enables the Webapp on port 9120
with `public_url: http://localhost:9120`. The basic sign-in provider is only
used behind an authenticated SSH tunnel; do not expose it directly on the
Internet. Create or change the password with `hermes webapp password` inside
the container and restart it. All credentials stay on the VPS.

For a public HTTPS hostname, configure a supported OAuth or OIDC provider,
verify DNS and TLS, update the runtime public URL, and only then enable a
reverse proxy. No anonymous or password-only public access.
