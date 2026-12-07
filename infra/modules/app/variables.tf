variable "name" {
  type = string
}

variable "project_id" {
  type = string
}

variable "region" {
  type = string
}

variable "initial_image" {
  description = "Placeholder used only when the service/job is first created; deploys replace it."
  type        = string
  default     = "us-docker.pkg.dev/cloudrun/container/hello"
}

variable "cpu" {
  type    = string
  default = "2"
}

variable "memory" {
  type    = string
  default = "4Gi"
}

variable "concurrency" {
  description = "Requests per instance. Playwright/Chromium work is memory hungry."
  type        = number
  default     = 10
}

variable "max_instances" {
  description = "Upper bound on instances; caps spend and Cloud SQL connections."
  type        = number
  default     = 2
}

variable "public" {
  description = "Allow unauthenticated access (a public website)."
  type        = bool
  default     = true
}

variable "network_id" {
  type = string
}

variable "subnet_id" {
  type = string
}

variable "sql_connection_name" {
  type = string
}

variable "sources_bucket" {
  type = string
}

variable "database_url" {
  type      = string
  sensitive = true
}

variable "redis_url" {
  type      = string
  sensitive = true
}

variable "env" {
  description = "Plain environment variables."
  type        = map(string)
  default     = {}
}

variable "manual_secret_env" {
  description = "Environment variable name => hand-managed Secret Manager secret ID (must have a version)."
  type        = map(string)
  default     = {}
}

variable "plan_service_account" {
  description = "Email of the CI plan identity, granted read access to the generated secrets."
  type        = string
  default     = null
}
