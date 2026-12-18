# P13 ARM64 image hardening follow-up

**17 December 2026 | P13 is still blocked.** This is an image candidate comparison, not a release attestation. It does not supersede the earlier cumulative report or apply to a differently built image, AMD64, or a deployed stack.

## Verified edge change

The edge now builds from the official Alpine Linux 3.25 index pinned by digest, with the signed Alpine NGINX package pinned at `1.30.9-r0`. The local and pilot server snippets still load from `/etc/nginx/conf.d`; routes, body/rate limits, and trusted headers are unchanged. The minimal top-level configuration preserves the unprivileged NGINX worker and foreground process with graceful shutdown. No Compose ports, credentials, or privileges changed.

- Exact local image ID: `sha256:54728dff30ef53fd6ee4c76308f5514af4755daea9cac9be166c220b1f955464` (`linux/arm64`).
- Fresh Trivy result: **0 critical, 0 high**. Scanner included OS and discovered language packages, with no ignores.
- Network-isolated smoke: `nginx -t` passed; the image advertises the HTTP SSL module. A disposable upstream on an internal Docker network passed the Compose-style `wget` health probe and real reverse proxy over TLS 1.2 and TLS 1.3. The edge rejected a bad trust chain, wrong hostname, and access to the internal learner route. No host ports were published.
- The smoke used a mock upstream, not the signed-owner flow. The separate integrated run below exercised the real owner flow; its Compose image is a different exact ID.

## Other images

| Exact observation | Critical | High | Decision |
|---|---:|---:|---|
| Previous release edge, historical build | 1 | 73 | Historical baseline only |
| Official NGINX 1.30.9 Alpine Slim ARM64 | 0 | 6 | BusyBox findings; not adopted |
| Buddy rebuilt edge above | 0 | 0 | Adopted locally, no deployment |
| Official Python 3.12.16 Alpine 3.25 ARM64 | 0 | 1 | `sqlite-libs` 3.54.1-r0; wait for signed patched ARM64 3.54.1-r1; application and sandbox builds unverified |
| PostgreSQL 16.16 Alpine 3.25 ARM64 with su-exec candidate | 1 | 30 | Scanner still reports `gosu` Go stdlib; do not adopt |
| Current local Temporal CLI 1.10.2 ARM64 | 0 | 10 | Three BusyBox package findings, two x/net, five Go toolchain findings; no pin change |

The PostgreSQL candidate started on a fresh disposable volume, accepted authenticated SQL, and produced a schema dump. It is not a proven data migration: changing from glibc to musl and changing the PostgreSQL UID both matter for existing volumes. The registry Temporal server image is not a drop-in replacement for the current CLI-based SQLite history/recovery fixture. No vulnerable item was waived.

Trivy `0.77.0`, public advisory DB updated `2026-12-17T13:12:33.173774472Z`, DB SHA-256 `6a8168b6f888017e2906f68ea9847cfb46f0f3adcb5baf755fde50a2c43f7ac5`. Exact local edge report SHA-256 `672737df93327147e42c122bf20691cf02e746deef5b5f5416a3bb7eb3eb09d2`. These are scanner observations, not a signed release seal. Only advisory data and public image coordinates were fetched; the local candidate scan ran offline.

Sources: [Alpine package index and branches](https://pkgs.alpinelinux.org/packages), [NGINX stable releases](https://github.com/nginx/nginx/releases), [official PostgreSQL image builds](https://github.com/docker-library/postgres), [Temporal CLI source at v1.10.2](https://github.com/temporalio/cli/tree/v1.10.2), [Go security releases](https://go.dev/doc/devel/release).

## Integrated edge recheck

The existing signed-owner pinned-CA TLS test and the existing P13-T06 pin, four-image inventory, and non-destructive recreate test passed serially: **2 passed in 38.86 seconds**. A clean standard Compose setup first built and brought up all four default stack services. The focus run used the dedicated local socket, empty scratch Docker credentials, and `docker-compose` with `DOCKER_BUILDKIT` and `DOCKER_CONTEXT` unset. Neither deployment nor a live integration was involved. The preceding test entry point had returned an opaque Compose error; this run establishes the working invocation, not a certain root cause for the earlier failure.

```sh
python -m pytest -q --require-no-skips tests/p13/test_tls_edge.py tests/test_foundation.py::test_p13_t06_fresh_pinned_images_and_nondestructive_recreate
```

The Compose build reused the scanned edge's rootfs layers but added a build label, so the running image was `sha256:72ab7b9201a7357a78dd8f070cad1f20bd127f7f6508c0e63596f80eb9cbaf2b`, with 18 components and SBOM SHA-256 `f0eb82a8f2aee2a8e19972fffdb40de5a1c5b78f71a93aece4f58676aa5b7f24`. **Do not reuse the standalone scan for this exact local ID:** the complete independently generated v2 report must bind all four prepared runtime images plus supporting images for P13. The focused pass is not a release seal.
