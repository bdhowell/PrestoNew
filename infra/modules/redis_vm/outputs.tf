output "redis_url" {
  value     = "redis://:${random_password.redis.result}@${google_compute_address.redis.address}:6379/0"
  sensitive = true
}

output "password_secret_id" {
  value = google_secret_manager_secret.password.id
}

output "instance_name" {
  value = google_compute_instance.redis.name
}

output "zone" {
  value = google_compute_instance.redis.zone
}
