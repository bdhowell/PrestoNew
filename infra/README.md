# Infrastructure (GCP, prod)

Project `presto-516720`, region `us-central1`. Terraform state lives in
`gs://presto-516720-tfstate`. GitHub Actions authenticates with Workload Identity
Federation (no service-account keys).

```
posteralchemy.ai, www (Cloud DNS zone "posteralchemy", Cloud Run domain mappings,
  │                    Google-managed TLS; www redirects to the apex)
  ▼
Cloud Run "presto" (0–2 instances, 2 vCPU / 4 GiB, session affinity)
  │  /cloudsql socket ──▶ Cloud SQL Postgres 17 (db-f1-micro, pgvector, 7 daily backups)
  │  Direct VPC egress (private ranges only)
  │        └──▶ Redis 7.4 on e2-micro VM, 10.10.0.10 (sessions, edit leases)
  ├─ GCS bucket presto-516720-sources (uploaded sources)
  └─ internet ──▶ OpenAI, IBM Docling SaaS, Resend SMTP
Cloud Run job "presto-migrate" runs schema/migrate.py before each release.
Images live in Artifact Registry; secrets in Secret Manager.
```

External services (configured in `envs/prod/terraform.tfvars` `app_env`, keys in
Secret Manager):

| Service | Used for | Notes |
|---|---|---|
| OpenAI | generation, summarization, embeddings | `OPENAI_MODEL`, `SUMMARIZATION_MODEL`, `OPENAI_EMBEDDING` |
| IBM Docling SaaS | parsing uploaded documents | `DOCLING_SERVICE_URL`; formula enrichment off (`DOCLING_ENABLE_ENRICHMENT=false`) |
| Resend | outgoing mail from `wikkit@posteralchemy.ai` | SMTP on 587 with STARTTLS; DKIM, `send`/`rsend` and DMARC (`p=none`) records in `domain_extra_records` |
| ImprovMX | incoming mail forwarding | MX and SPF records in Terraform; forwarding rules set in ImprovMX |
| Namecheap | domain registration | name servers point at Cloud DNS |

| Path | Applied by | Contents |
|---|---|---|
| `bootstrap/` | a human, once | APIs, state bucket, WIF pool, CI service accounts, hand-managed secret containers, optional budget |
| `envs/prod/` | GitHub Actions | network, Redis VM, Cloud SQL, bucket, Artifact Registry, Cloud Run service and job, generated secrets |
| `modules/` | | building blocks used by `envs/prod` |
| `scripts/seed-secrets.sh` | a human | adds values to hand-managed secrets |

## Cost

Estimated monthly spend at minimal usage, from us-central1 list prices (December
2026) and the sizes configured here. Check the Billing console for actual figures.

| Item | Monthly | Notes |
|---|---|---|
| Cloud SQL db-f1-micro | ~$7.70 | always on; cannot scale to zero |
| Cloud SQL 10 GB SSD + 7 backups | ~$2 | storage auto-grows |
| Redis VM (e2-micro, 10 + 1 GB pd-standard) | $0 or ~$6.50 | free only if it is the billing account's one free-tier e2-micro |
| Cloud Run service and job | ~$0 | scales to zero; light use stays in the free tier |
| Cloud DNS zone | ~$0.20 | plus negligible query charges |
| Artifact Registry | ~$0–0.30 | cleanup policies keep storage flat |
| Secret Manager, GCS, logging, egress | < $0.50 | mostly free tier |
| **GCP total** | **~$10–12** | ~$17–19 if the VM is not free-tier |

Outside GCP: OpenAI and the IBM Docling SaaS are billed per use (OpenAI is likely
the largest variable cost); Resend is free up to 3,000 emails/month (100/day);
ImprovMX's forwarding is free; the `.ai` domain renews at Namecheap for roughly
$70–100/year.

What would raise the GCP bill:

- `min_instance_count = 1` to avoid cold starts: ≈ $30–60/month more for an
  always-on 2 vCPU / 4 GiB instance.
- A larger database tier (`db-g1-small` ≈ $25/month) or `REGIONAL` availability
  (about double).
- Sustained traffic beyond Cloud Run's free tier.

No budget alert is active yet; see **Budget** under Operations to enable one.

## Secrets

| Secret | Source | Env var |
|---|---|---|
| `secret-key` | seed script (random) | `SECRET_KEY` |
| `sharing-encryption-key` | seed script (random Fernet key) | `SHARING_ENCRYPTION_KEY` |
| `openai-api-key` | seed script (prompt) | `OPENAI_API_KEY` |
| `docling-service-api-key` | seed script (prompt) | `DOCLING_SERVICE_API_KEY` |
| `smtp-password` | by hand (Resend API key, sending access to posteralchemy.ai) | `SMTP_PASSWORD` |
| `database-url` | Terraform (generated password) | `DATABASE_URL` |
| `redis-url` | Terraform (generated password) | `REDIS_URL`, `MEMORYSTORE_REDIS_URL` |
| `presto-redis-password` | Terraform | read by the Redis VM at boot |

Hand-managed values never enter Terraform state. The generated database and
Redis passwords are in state, which is why the state bucket is private and
versioned. Cloud Run reads `latest` when a revision is created, so rotated
values apply on the next deploy.

To add a hand-managed secret (e.g. `smtp-password`): add it to
`manual_secrets` in `bootstrap/variables.tf`, apply bootstrap, add a value
(`printf %s "$VALUE" | gcloud secrets versions add smtp-password --data-file=- --project presto-516720`),
then map it in `envs/prod/terraform.tfvars` `manual_secret_env`.

## First-time setup

Prerequisites: Owner on the project, `gcloud`, `terraform` ≥ 1.9, `gh`.

```sh
gcloud auth application-default login
gcloud config set project presto-516720

# 1. Bootstrap. Already done for presto-516720; its state is in
#    gs://presto-516720-tfstate/bootstrap, so just `terraform init && terraform apply`
#    to change it. For a brand-new project: comment out the backend block in
#    versions.tf, apply with local state, restore the block, then migrate.
cd infra/bootstrap
terraform init
terraform apply
terraform init -migrate-state   # new project only, after restoring the backend block

# 2. GitHub repository variables (prints the gh commands)
terraform output -raw github_variables_command | sh

# 3. Secret values
../scripts/seed-secrets.sh

# 4. Create a "production" environment in GitHub (Settings → Environments).
#    Optionally add required reviewers to gate deploys.
```

Then merge to `main`. The **Deploy** workflow applies `envs/prod` (the first run
takes ~15 minutes, mostly Cloud SQL), builds the image, runs migrations (which
loads `schema/schema.sql` into the empty database) and deploys. The URL is in
the workflow summary and `terraform output service_url`.

To run `envs/prod` locally (e.g. to debug the first apply):

```sh
cd infra/envs/prod && terraform init && terraform plan
```

## Workflows

- `terraform-plan.yml`: on PRs touching `infra/`, runs fmt, validate and a
  read-only plan (no state lock) as the `github-plan` identity. The plan is
  shown in the job summary.
- `deploy.yml`: on push to `main` (and manual dispatch), as `github-deploy`, which
  only `refs/heads/main` can assume: `terraform apply`, image build and push
  tagged with the commit SHA, migration job, `gcloud run deploy`.

Terraform ignores image changes on the service and job; the workflow owns them.
Configuration changes (env vars, CPU/memory) go through Terraform and roll out
a new revision using the currently deployed image.

## Operations

**Logs:** `gcloud run services logs read presto --region us-central1`, or Logs
Explorer.

**Roll back:** pick a revision in the console, or
`gcloud run services update-traffic presto --region us-central1 --to-revisions REVISION=100`.

**Database shell:**
```sh
cloud-sql-proxy presto-516720:us-central1:presto-db --port 5433 &
psql "postgresql://presto:$(gcloud secrets versions access latest --secret database-url | sed -E 's|.*://presto:([^@]+)@.*|\1|')@localhost:5433/presto"
```

**Migrations:** add the `.sql` file to `schema/`, append its name to
`schema/migrations.txt`, and keep `schema/schema.sql` current. The migration
job applies pending entries in order, recording them in `schema_migrations`.

**Redis VM shell:** `gcloud compute ssh presto-redis --zone us-central1-a --tunnel-through-iap`,
then `docker logs redis`.

**Patching the Redis VM** (about monthly): Container-Optimized OS auto-update
is disabled because the VM has no internet route. Replace the VM to pick up the
latest COS image (data persists on `presto-redis-data`; sessions survive thanks
to AOF, and the app tolerates the ~1 minute gap):
```sh
cd infra/envs/prod
terraform apply -replace=module.redis.google_compute_instance.redis
```
To upgrade Redis itself, change `redis_image_tag` and replace the VM the same way.

**Custom domain:** `posteralchemy.ai` is registered at Namecheap, whose name
servers point at the Cloud DNS zone `posteralchemy` (see `terraform output
domain_name_servers`). `modules/domain` manages the zone, the Cloud Run domain
mappings for the apex and `www`, the records those mappings need, and the apex
TXT values (`domain_txt_records`); add others, such as email DKIM records, with
`domain_extra_records`. The app redirects `www` to the apex (`hosts.py`).

A mapping can only be created by an account that is a verified owner of the
domain in Google Search Console, and the deploy service account is not one. The
existing mappings were created with `gcloud beta run domain-mappings create` and
imported (`envs/prod/imports.tf`); they are protected with `prevent_destroy`.
To map another host, verify ownership as a project owner, create the mapping with
gcloud, then add it to `modules/domain` with an import block.

**Budget:** set `billing_account` (and optionally `budget_alert_emails`) in
`bootstrap/terraform.tfvars` and apply bootstrap.

## Notes and limits

- Email is sent through Resend's SMTP relay on port 587 (Cloud Run blocks
  port 25). Incoming mail to the domain is forwarded by ImprovMX.
- Cloud Run caps HTTP/1 request bodies at 32 MiB, so upload limits are set to 30 MB.
- `max_instances = 2` and concurrency 10 keep the app within db-f1-micro's
  ~25 connections, since the app opens a connection per operation.
- Scale-to-zero means a cold start of several seconds after idle periods. Set
  `min_instance_count = 1` in `modules/app` to avoid it (≈ $30–60/month more).
- AI upscaling methods need model weights in `cache/models` (not in the image);
  `lanczos` and `vector` work without them.
- An org policy restricting `allUsers` (domain-restricted sharing) would block
  public access. If the first apply fails on the `allUsers` binding, replace it
  with `invoker_iam_disabled = true` on the Cloud Run service.
