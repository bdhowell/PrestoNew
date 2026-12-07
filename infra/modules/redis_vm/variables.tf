variable "name" {
  type = string
}

variable "project_id" {
  type = string
}

variable "region" {
  type = string
}

variable "zone" {
  description = "Must be in us-central1, us-west1 or us-east1 for the e2-micro free tier."
  type        = string
}

variable "subnet_id" {
  type = string
}

variable "ip_address" {
  description = "Fixed internal address within the subnet."
  type        = string
}

variable "network_tag" {
  type = string
}

variable "dockerhub_repository_url" {
  type = string
}

variable "dockerhub_repository_name" {
  type = string
}

variable "dockerhub_repository_location" {
  type = string
}

variable "redis_image_tag" {
  description = "Tag of the official redis image. Must be 7.0 or newer (PEXPIRETIME)."
  type        = string
  default     = "7.4"
}

variable "maxmemory" {
  type    = string
  default = "256mb"
}

variable "data_disk_gb" {
  type    = number
  default = 1
}
