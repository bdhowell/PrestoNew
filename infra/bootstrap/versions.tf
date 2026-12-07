terraform {
  required_version = ">= 1.9"

  required_providers {
    google = {
      source  = "hashicorp/google"
      version = ">= 6.20, < 8.0"
    }
  }

  # This configuration creates the state bucket, so a fresh bootstrap must
  # comment this block out for the first apply (local state), then restore it
  # and run `terraform init -migrate-state`.
  backend "gcs" {
    bucket = "presto-516720-tfstate"
    prefix = "bootstrap"
  }
}

provider "google" {
  project = var.project_id
  region  = var.region

  # Bill API calls (e.g. Billing Budgets) to this project when using user credentials.
  billing_project       = var.project_id
  user_project_override = true
}
