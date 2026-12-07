variable "name" {
  type = string
}

variable "region" {
  type = string
}

variable "database_version" {
  type    = string
  default = "POSTGRES_17"
}

variable "tier" {
  description = "db-f1-micro (shared core, ~0.6 GB) is the cheapest; db-g1-small is the next step."
  type        = string
  default     = "db-f1-micro"
}

variable "disk_autoresize_limit" {
  description = "Upper bound in GB for automatic storage growth."
  type        = number
  default     = 50
}

variable "database" {
  type = string
}

variable "user" {
  type = string
}
