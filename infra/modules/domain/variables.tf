variable "project_id" {
  type = string
}

variable "region" {
  type = string
}

variable "domain" {
  description = "Apex domain, e.g. posteralchemy.ai. Its registrar must delegate to the zone's name servers."
  type        = string
}

variable "zone_name" {
  description = "Cloud DNS managed zone name."
  type        = string
}

variable "service" {
  description = "Cloud Run service the apex and www are mapped to."
  type        = string
}

variable "txt_records" {
  description = "TXT values for the apex, e.g. google-site-verification and SPF."
  type        = list(string)
  default     = []
}

variable "extra_records" {
  description = "Other records, keyed by \"<name> <type>\" with name relative to the domain (\"@\" for the apex), e.g. DKIM CNAMEs."
  type        = map(list(string))
  default     = {}
}
