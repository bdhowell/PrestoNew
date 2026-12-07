output "state_bucket" {
  value = google_storage_bucket.tfstate.name
}

output "workload_identity_provider" {
  description = "GitHub variable GCP_WIF_PROVIDER."
  value       = google_iam_workload_identity_pool_provider.github.name
}

output "plan_service_account" {
  description = "GitHub variable GCP_PLAN_SA."
  value       = google_service_account.github_plan.email
}

output "deploy_service_account" {
  description = "GitHub variable GCP_DEPLOY_SA."
  value       = google_service_account.github_deploy.email
}

output "github_variables_command" {
  description = "Sets the repository variables used by the workflows."
  value       = <<-EOT
    gh variable set GCP_PROJECT_ID   --body '${var.project_id}'
    gh variable set GCP_REGION       --body '${var.region}'
    gh variable set GCP_WIF_PROVIDER --body '${google_iam_workload_identity_pool_provider.github.name}'
    gh variable set GCP_PLAN_SA      --body '${google_service_account.github_plan.email}'
    gh variable set GCP_DEPLOY_SA    --body '${google_service_account.github_deploy.email}'
  EOT
}
