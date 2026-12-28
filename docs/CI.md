# CI/CD and release controls

The repository includes [GitHub Actions CI and image publication](../.github/workflows/ci.yml), a [Kubernetes rollout script](../deploy/rollout.sh) and [deployment templates](../deploy/k8s/). Follow [Production operations](DEVOPS.md) for cluster setup, DNS, validation, recovery and scaling.

## Set up once

1. Protect `main`. Require a pull request, review by someone other than the author and the `verify` check. Run the workflow once to make the check selectable. Require additional review for changes under `.github/workflows/`, `deploy/`, `scripts/`, dependencies and the Dockerfile.
2. Enable GitHub Actions with read-only repository permissions by default. Allow the release job to write packages for this repository. Create a [GitHub environment](https://docs.github.com/en/actions/how-tos/deploy/configure-and-manage-deployments/manage-environments) named `release` **before** dispatching. Restrict it to protected `main`, require an independent approver and prevent self-approval where supported. If the plan cannot enforce these protections, keep publication disabled until equivalent controls are in place.
3. Configure the [GitHub Container Registry](https://docs.github.com/en/actions/tutorials/publish-packages/publish-docker-images) package with the intended visibility and access. Give each cluster a pull-only identity. Keep production credentials and kubeconfigs out of build runners. CI uses disposable database credentials and a generated admin key.
4. Review pinned dependencies and the lockfile. Before first production use, pin reviewed Actions to full commit SHAs and base images to digests, add a dependency and image vulnerability gate, and enforce image signature and provenance verification in admission policy. These controls are **not automated** in the included workflow.
5. Limit the deployment identity to its namespace. Protect access to deployment logs and schema jobs. A principal allowed to create workloads may be able to mount namespace secrets. Restrict it to a dedicated, audited deployment environment. Allow one deployment per namespace at a time.

## What runs

| Event | Verification | Publish | Deploy |
| --- | --- | --- | --- |
| Pull request or push to main | Yes | No | No |
| Manual dispatch with publish off | Yes | No | No |
| Manual dispatch from main with publish on | Yes | After release approval | Separate operator-controlled promotion |

The workflow rebuilds the dashboard using Node 22 and the lockfile, installs Python 3.12 dependencies, runs unit tests and a local load smoke, and validates both Compose files. It builds the scale image once, initializes disposable PostgreSQL, checks two stores against Redis and PostgreSQL, starts the container in production mode and checks readiness, frontend assets and rejection of an unauthenticated admin request. CI runs on Linux AMD64. Ensure the cluster has matching nodes or build and verify additional architectures before promotion.

The publication job transfers the tested image as a one-day Actions artifact, then pushes it to GHCR tagged with the full commit SHA. It records the digest in the job summary. Both staging and production should consume that identical digest. A manual workflow dispatch on a PR branch cannot publish.

## Reproduce the local gates

Run from a clean checkout in a disposable development environment. Leave real provider credentials and live database URLs unset.

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt -r requirements-scale.txt -r requirements-test.txt
python -m pip check
(cd dashboard && npm ci && npm run build)
python -m unittest discover
python scripts/load_smoke.py --requests 200 --workers 10
bash -n deploy/rollout.sh
actionlint .github/workflows/ci.yml
kubeconform -strict -summary deploy/k8s
docker build --build-arg INSTALL_SCALE_DEPS=1 -t employees:verify .
```

The load smoke uses a temporary SQLite database and local records. It does not establish HTTP, OCR, provider, or multi-replica capacity. For the service check, create an isolated database named `platform_ci` and an isolated Redis instance. Inject their URLs into that shell only. The script deliberately creates test accounts, orders and shared state.

```bash
python -m scripts.init_schema
CI_DISPOSABLE_DB=yes DB_AUTO_MIGRATE=0 python -m scripts.check_scale
```

## Release and promote

1. Merge the reviewed PR. Run **Platform verification** on `main` with **publish** enabled. Review test logs, artifact source SHA, dependency changes and scan reports. Approve publication only after the gates pass.
2. Record the full image reference from the job summary, source commit, schema diff, previous digest, rollback decision, owner and change window in the release record. Use the deployment scripts from that same reviewed commit.
3. Run the preflight and rollout commands in [DEVOPS.md](DEVOPS.md) in staging. Save the readiness, browser, tenant isolation and representative load-test results. Check email/password sessions across two pods and revoke a link while the other pod is serving requests.
4. Have an independent operator approve production. Freeze concurrent rollouts. Take a restore point, run the production preflight, then run the same script against the production context with the approved digest. The `APPROVED_DIGEST` comparison is a typo guard. Authorization belongs to the protected release process and cluster RBAC.
5. Observe through a normal traffic window and record the actual digest and outcomes. Retain the previous working image and static assets until the rollback window has passed.

To automate CD later, use separate protected staging and production jobs with short-lived provider identities, deployment concurrency of one per environment and a runner that can reach the private cluster API. Pass the digest as a job output. Use the same rollout script, require the staging smoke gate before production approval and fail closed on missing inputs. No cluster credentials or provider-specific trust configuration are included.
