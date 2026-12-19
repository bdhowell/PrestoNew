project_id = "presto-516720"
region     = "us-central1"
zone       = "us-central1-a"

# From `terraform output plan_service_account` in infra/bootstrap.
plan_service_account = "github-plan@presto-516720.iam.gserviceaccount.com"

# The custom domain (registered at Namecheap, name servers pointed at Cloud DNS),
# mapped to the presto service for the apex and www; see modules/domain.
domain          = "posteralchemy.ai"
public_base_url = "https://posteralchemy.ai"
domain_txt_records = [
  # Search Console ownership for the project owner account.
  "google-site-verification=DG1ccZt65EieC_pe6LSkeoLh0NM-pwjFkbEviUFVU8g",
  # The domain's only SPF record: add other senders (e.g. SMTP2GO) as includes here.
  "v=spf1 include:spf.improvmx.com ~all",
]
domain_extra_records = {
  # Incoming mail: ImprovMX forwards addresses at the domain (e.g. scott@) to Gmail.
  "@ MX" = ["10 mx1.improvmx.com.", "20 mx2.improvmx.com."]
}

# Hand-managed secrets (containers created by infra/bootstrap; values added with
# infra/scripts/seed-secrets.sh). Every secret listed here must have a version.
manual_secret_env = {
  SECRET_KEY              = "secret-key"
  SHARING_ENCRYPTION_KEY  = "sharing-encryption-key"
  OPENAI_API_KEY          = "openai-api-key"
  DOCLING_SERVICE_API_KEY = "docling-service-api-key"
  # SMTP_PASSWORD         = "smtp-password"
}

# Non-secret settings (see the tracked ENV template for the full list).
# Infrastructure-derived settings (PUBLIC_BASE_URL, GCS_BUCKET, SESSION_*,
# MULTIPLE_SERVERS, SYSTEM_PURGE_ENABLED) are set in main.tf; values here win.
app_env = {
  APPLICATION_NAME = "AutoPoster"
  LOG_LEVEL        = "info"

  # Console mail logs messages (including verification links) instead of sending.
  # Switch to smtp once a provider is chosen; Cloud Run blocks outbound port 25.
  MAIL_BACKEND = "console"
  MAIL_FROM    = "wikkit@localhost"
  # SMTP_HOST     = "smtp.example.com"
  # SMTP_PORT     = "587"
  # SMTP_USERNAME = "apikey"
  # SMTP_SECURITY = "starttls"

  # Seconds of inactivity before sign-out (requests and user activity renew it).
  SESSION_MAX_AGE   = "7200"
  MULTIUSER_TIMEOUT = "300"

  # Cloud Run caps HTTP/1 request bodies at 32 MiB.
  POSTER_UPLOAD_MAX_MB     = "30"
  POSTER_ATTACHMENT_MAX_MB = "30"

  DOCLING_SERVICE_URL       = "https://api.aws-c1.dcls.saas.ibm.com/20261027-2135-4822-40ab-411460ff8b44"
  DOCLING_ENABLE_ENRICHMENT = "false"

  OPENAI_MODEL                   = "gpt-5.5"
  OPENAI_EMBEDDING               = "text-embedding-3-small"
  SUMMARIZATION_MODEL            = "gpt-4.1"
  SUMMARIZATION_VARIANCE_DIVISOR = "22"

  POSTER_PRICE             = "29.95"
  PRINT_INTERVAL           = "1"
  PRINT_INTERVAL_THRESHOLD = "3"

  DIAGRAM_LEGIBILITY_THRESHOLD = "0.7"

  # Wikkit word-by-word reveal, in milliseconds per word (0/0 disables it).
  CHAT_WORD_INTERVAL  = "60"
  CHAT_WORD_DEVIATION = "20"
}
