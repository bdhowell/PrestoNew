output "service_name" {
  value = google_cloud_run_v2_service.app.name
}

output "service_uri" {
  value = google_cloud_run_v2_service.app.uri
}

output "job_name" {
  value = google_cloud_run_v2_job.migrate.name
}

output "runtime_service_account" {
  value = google_service_account.run.email
}
