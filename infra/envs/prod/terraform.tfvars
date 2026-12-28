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

  # Outgoing mail through Resend: DKIM key, bounce/SPF subdomains, DMARC.
  "resend._domainkey TXT" = ["\"p=MIGfMA0GCSqGSIb3DQEBAQUAA4GNADCBiQKBgQDpmgl43X2TPgLH38UFYc+bWhhO4a6mSFexquQhVhm/8YV1FgFKF6mYIGdFhKB8DgZVm3QzA6PcnxdqFlr2/dLNZQIpWPelTlLma0nzECG6yXmG5FvEnHNy2f5bjIOo1VqJLcYBtSag8dDgbx/ImSNJO4Ij0OQC6ELAVowqIYDpbwIDAQAB\""]
  "send CNAME"            = ["send.forge.rmta.net."]
  "rsend CNAME"           = ["rsend.forge.rmta.net."]
  "_dmarc TXT"            = ["\"v=DMARC1; p=none;\""]
}

# Hand-managed secrets (containers created by infra/bootstrap; values added with
# infra/scripts/seed-secrets.sh). Every secret listed here must have a version.
manual_secret_env = {
  SECRET_KEY              = "secret-key"
  SHARING_ENCRYPTION_KEY  = "sharing-encryption-key"
  OPENAI_API_KEY          = "openai-api-key"
  DOCLING_SERVICE_API_KEY = "docling-service-api-key"
  # A Resend API key with sending access to posteralchemy.ai only.
  SMTP_PASSWORD = "smtp-password"
}

# Non-secret settings (see the tracked ENV template for the full list).
# Infrastructure-derived settings (PUBLIC_BASE_URL, GCS_BUCKET, SESSION_*,
# MULTIPLE_SERVERS, SYSTEM_PURGE_ENABLED) are set in main.tf; values here win.
app_env = {
  APPLICATION_NAME = "Poster Alchemy"
  LOG_LEVEL        = "info"

  # Mail goes through Resend's SMTP relay (Cloud Run blocks outbound port 25).
  # The domain's DKIM, SPF (send/rsend) and DMARC records are in domain_extra_records.
  MAIL_BACKEND  = "smtp"
  MAIL_FROM     = "Poster Alchemy <wikkit@posteralchemy.ai>"
  SMTP_HOST     = "smtp.resend.com"
  SMTP_PORT     = "587"
  SMTP_USERNAME = "resend"
  SMTP_SECURITY = "starttls"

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
