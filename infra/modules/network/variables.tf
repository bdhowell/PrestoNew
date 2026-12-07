variable "name" {
  type = string
}

variable "region" {
  type = string
}

variable "cidr" {
  description = "Subnet range. Cloud Run Direct VPC egress needs at least a /26."
  type        = string
}

variable "redis_tag" {
  description = "Network tag carried by the Redis VM."
  type        = string
  default     = "redis"
}
