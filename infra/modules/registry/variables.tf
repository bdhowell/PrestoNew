variable "name" {
  type = string
}

variable "region" {
  type = string
}

variable "keep_images" {
  description = "Number of most recent application images always retained."
  type        = number
  default     = 10
}
