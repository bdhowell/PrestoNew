output "host" {
  value = "${var.region}-docker.pkg.dev"
}

output "app_repository_url" {
  value = "${var.region}-docker.pkg.dev/${google_artifact_registry_repository.app.project}/${google_artifact_registry_repository.app.repository_id}"
}

output "dockerhub_repository_url" {
  value = "${var.region}-docker.pkg.dev/${google_artifact_registry_repository.dockerhub.project}/${google_artifact_registry_repository.dockerhub.repository_id}"
}

output "dockerhub_repository_name" {
  value = google_artifact_registry_repository.dockerhub.name
}

output "dockerhub_repository_location" {
  value = google_artifact_registry_repository.dockerhub.location
}
