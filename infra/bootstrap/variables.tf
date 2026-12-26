variable "project_id" {
  description = "GCP project ID."
  type        = string
}

variable "region" {
  description = "Default region."
  type        = string
  default     = "us-central1"
}

variable "github_repository" {
  description = "GitHub repository allowed to authenticate, as owner/name."
  type        = string
}

variable "manual_secrets" {
  description = <<-EOT
    Secret Manager secrets whose values are added by hand (never via Terraform),
    so they stay out of Terraform state. See infra/scripts/seed-secrets.sh.
  EOT
  type        = set(string)
  default     = ["secret-key", "sharing-encryption-key", "openai-api-key", "docling-service-api-key", "smtp-password"]
}

variable "billing_account" {
  description = "Billing account ID (XXXXXX-XXXXXX-XXXXXX). Leave null to skip the budget."
  type        = string
  default     = null
}

variable "monthly_budget" {
  description = "Monthly budget amount in budget_currency. Used only when billing_account is set."
  type        = number
  default     = 50
}

variable "budget_currency" {
  description = "Currency of the billing account."
  type        = string
  default     = "USD"
}

variable "budget_alert_emails" {
  description = "Extra email recipients for budget alerts. Billing admins are always notified."
  type        = list(string)
  default     = []
}
