variable "project_id" {
  type = string
}

variable "region" {
  type    = string
  default = "us-central1"
}

variable "zone" {
  description = "Zone for the Redis VM (free tier: us-central1, us-west1 or us-east1)."
  type        = string
  default     = "us-central1-a"
}

variable "name" {
  description = "Base name for resources."
  type        = string
  default     = "presto"
}

variable "subnet_cidr" {
  type    = string
  default = "10.10.0.0/24"
}

variable "redis_ip" {
  type    = string
  default = "10.10.0.10"
}

variable "redis_image_tag" {
  type    = string
  default = "7.4"
}

variable "sql_tier" {
  type    = string
  default = "db-f1-micro"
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
  type    = number
  default = 10
}

variable "max_instances" {
  type    = number
  default = 2
}

variable "public_base_url" {
  description = "Public URL used in emailed links. Null uses the default run.app URL."
  type        = string
  default     = null
}

variable "app_env" {
  description = "Plain (non-secret) application settings."
  type        = map(string)
  default     = {}
}

variable "manual_secret_env" {
  description = "Environment variable => hand-managed secret ID (created in infra/bootstrap)."
  type        = map(string)
  default     = {}
}

variable "plan_service_account" {
  description = "CI plan identity (output of infra/bootstrap)."
  type        = string
  default     = null
}

variable "domain" {
  description = "Custom apex domain mapped to the service (with www), with DNS in Cloud DNS. Null for none."
  type        = string
  default     = null
}

variable "domain_txt_records" {
  description = "TXT values for the apex (Search Console verification, SPF)."
  type        = list(string)
  default     = []
}

variable "domain_extra_records" {
  description = "Other DNS records keyed by \"<name> <type>\" (name relative to the domain, \"@\" for the apex)."
  type        = map(list(string))
  default     = {}
}
