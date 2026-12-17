# Security Baseline — API Authentication and Role Authorization

Status: **IMPLEMENTED ON `main`**. API authentication and role-based authorization were merged through [PR #22](https://github.com/forgeblueai/ai-order-processing-agent/pull/22) on 2026-10-19. This document describes the current main-branch baseline and its limitations; it is not a production-readiness certification.

## Verified pre-change exposure

Before PR #22, the `app/api/orders.py` router lacked authentication and authorization dependencies, allowing unauthenticated access to order data and lifecycle transitions. State-machine legality did not authenticate the caller.

## Implemented boundary on `main`

`app/api/security.py` reads server-owned `ORDER_API_KEY_HASHES_JSON`, a JSON map from **64-character lowercase SHA-256 token digests** to non-empty lists of explicit roles. Configuration is validated and digest comparisons use `hmac.compare_digest`. Plaintext bearer tokens must never be committed or written to application logs.

| Endpoint | Required role |
| --- | --- |
| POST /api/v1/orders/process | operator |
| GET /api/v1/orders and GET /api/v1/orders/{id} | Any authenticated configured role (operator, reviewer, approver, sender) |
| POST /api/v1/orders/{id}/review and /ready | reviewer |
| POST /api/v1/orders/{id}/approve and /reject | approver |
| POST /api/v1/orders/{id}/response/draft, /response/send and /complete | sender |
| GET /health | public; returns health status only |

Authentication behavior:

- Missing or malformed server-side auth configuration: **503**, fail closed.
- Missing or invalid Bearer credentials: **401**, without disclosing whether a token exists.
- Valid credentials without the required role: **403**.
- A forbidden approval or send request must not mutate the persisted order state.
- Client input cannot declare its own role; role assignments come from server-side configuration.
- The current role model permits authenticated configured roles to inspect orders so that review and approval decisions can be made. It is a single-application authorization model, **not tenant isolation or per-record authorization**.

Use independent, high-entropy tokens per role for demonstrations. Generate credentials securely, store plaintext values outside version control, and configure only their SHA-256 digests. Never commit example credentials as if they were deployment secrets.

## Current `main` deployment boundary

The `docker-compose.yml` on `main` is an API-only local configuration:

- The API host port is bound to **127.0.0.1:8000**, not a wildcard interface.
- Authentication configuration is required; missing configuration prevents a usable authenticated API.
- The main Compose file does **not** provide the complete PostgreSQL + Ollama demo stack.
- Do not expose the API through a public reverse proxy or change the host bind to `0.0.0.0` without a separate deployment-security review.

The complete private API + PostgreSQL + Ollama runtime is being validated separately in [Draft PR #25](https://github.com/forgeblueai/ai-order-processing-agent/pull/25). That PR remains open, Draft, and unmerged; it must not be treated as part of `main` or as a public release.

## Test coverage

The merged test suite includes:

- Anonymous and wrong-role denial across the ten order API routes.
- Missing, malformed, and invalid authentication configuration/credentials.
- Four distinct role-specific credentials for the complete review/approval lifecycle.
- Negative checks proving unauthorized approval and send requests do not change stored state.
- A Compose guard against accidental wildcard host binding or omission of required authentication configuration.

The current PR #25 head also passed its CI workflow on 2026-11-20: [CI #120](https://github.com/forgeblueai/ai-order-processing-agent/actions/runs/44697177061).

## Known limitations — not production IAM

The current bearer-token/RBAC implementation does not claim:

- Enterprise identity-provider integration or managed identity lifecycle.
- Token rotation/revocation workflows suitable for production.
- Multi-tenant isolation or per-record access policies.
- Rate limiting or abuse detection.
- Complete audit attribution and centralized security monitoring.
- Public-facing TLS/reverse-proxy deployment hardening.

These controls require separate design and validation before public or multi-tenant deployment.

## Human-action semantics

The `response/send` endpoint records a human confirmation in the order lifecycle. It does **not** send an external email. A status transition must never be described as proof of external delivery.

## Release policy

Do not publicly expose the API or describe the system as production-ready based only on the merged authentication controls. The private-demo release gate, deployment threat model, identity lifecycle, tenant model, and external communication integration remain separate concerns.


## Ollama response boundary — PR #30 changes

The following controls are implemented on the PR #30 branch and are **not part of `main` unless and until the PR is merged**:

- The Ollama adapter requests `Accept-Encoding: identity` and rejects every non-identity or malformed `Content-Encoding` value before consuming the response body.
- The adapter accepts at most one syntactically valid, non-negative decimal `Content-Length` value. An invalid, duplicated, or declared oversized value is rejected.
- The adapter reads the body through HTTPX `iter_raw()`, which avoids its content decoders, and enforces a 1 MiB cumulative raw-response limit even when `Content-Length` is absent.
- Redirect following is disabled for this request.

These controls address the decompression and decoder-chain mechanisms described in the HTTPX advisories for this adapter. They do not establish that the advisories have been maintainer-validated, eliminate unrelated HTTPX risks, or make an arbitrary remote Ollama endpoint trustworthy. `OLLAMA_URL` remains deployment-controlled; remote use still requires a separately secured network path and endpoint trust assessment.

The test tool is moved to `requirements-dev.txt`; the runtime `requirements.txt` is intended for the application image only. This is dependency separation, not a production-readiness certification.


## Dependency lock policy — PR #30

The Python dependency source inputs are `requirements.in` and `requirements-dev.in`.
The corresponding `requirements.txt` and `requirements-dev.txt` are generated lock
files containing exact transitive versions and hashes. CI and the runtime image must
install them with pip hash-checking enabled (`--require-hashes`). Lock refreshes use
the pinned `pip-tools==7.7.0` generator through
`.github/workflows/refresh-python-locks.yml`; generated lock changes are committed
to the selected branch for review. The lock generator has write permission only in
its own job, is limited to non-main branches, requires a branch ref, and runs on a
same-repository branch push by the repository owner or explicit workflow dispatch.
It refuses to write directly to `main` or to a tag.

### Temporary accepted dependency risk — HTTPX

As of 2026-12-18, the lock intentionally pins `httpx==0.29.0`. The two advisories
below are tracked as unreviewed upstream reports and do not provide a maintainer-
confirmed fixed release in their current advisory records:

- [CVE-2026-142228 / GHSA-f8mw-528c-5fc8](https://github.com/advisories/GHSA-f8mw-528c-5fc8)
- [CVE-2026-142229 / GHSA-43xr-r7wq-4q5v](https://github.com/advisories/GHSA-43xr-r7wq-4q5v)

The pin makes the known tested version explicit; it does **not** make that version
free of the reported issues. The Ollama adapter mitigation is deliberately scoped:
it requests identity encoding, rejects non-identity or malformed encoding metadata,
rejects duplicate or invalid Content-Length headers, disables redirects, reads only
through `iter_raw()`, and caps the raw response at 1 MiB. This is not a general
HTTPX patch and does not make arbitrary remote `OLLAMA_URL` endpoints trusted.

The exception may be removed only after a maintainer-published HTTPX release is
verified to contain the relevant fixes, the lock files are regenerated, and the
Provider and integration suites pass against that released version. Upstream PR
status alone is not sufficient. Reassess this exception before each release and
at least monthly while it remains open.

## CI action and Ollama installer pinning — PR #30

All third-party Actions in the three validation workflows are pinned to full commit
SHAs with the corresponding release tag in a comment. Checkout credentials are not
persisted in validation jobs. The Real LLM workflow installs the pinned Ollama
`0.40.23` installer only after verifying the official release asset SHA-256
(`17659c2456c9e65a3b11056b76da51774911cb822f47bf44f7f3ecc0c40528a8`).
The source installer supports `OLLAMA_VERSION`; the workflow passes `0.40.22`
after verifying the official installer asset checksum from the
[Ollama v0.40.23 release](https://github.com/ollama/ollama/releases/tag/v0.40.23),
published on 2026-12-14 and marked as a stable release.
The model reference `qwen3:0.6b` remains a registry tag rather than a separately
pinned model digest and should be treated as a reproducibility limitation.

Dependabot is configured for weekly Python and GitHub Actions update checks. This
configuration does not establish that Dependabot security alerts, Code Scanning,
or Secret Scanning are enabled; their alert state remains independently unverified.

## Container hardening — PR #30

The API image uses the official multi-platform Python 3.12 slim index digest
`sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016`,
verified against the [Docker Official Image tag page](https://hub.docker.com/layers/library/python/3.12-slim).
It runs the application as UID/GID 10001. The local Compose service uses a read-only root filesystem, drops all Linux
capabilities, enables `no-new-privileges`, sets a PID limit, and grants a bounded
`/tmp` tmpfs plus a dedicated named `/data` volume for SQLite. The image creates
`/data` with UID/GID 10001 ownership, so database writes do not require making the
container root filesystem writable. The host port remains bound to loopback. CI
builds the image, calls the public health endpoint, creates the SQLite schema,
and inspects the resulting container settings. These controls improve the private
local demo boundary; they do not certify a public or multi-tenant deployment.
