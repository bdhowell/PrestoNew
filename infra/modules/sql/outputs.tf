output "connection_name" {
  value = google_sql_database_instance.this.connection_name
}

output "database_url" {
  description = "libpq URL over the Cloud Run /cloudsql Unix socket."
  value       = "postgresql://${google_sql_user.app.name}:${random_password.app.result}@/${google_sql_database.app.name}?host=/cloudsql/${google_sql_database_instance.this.connection_name}"
  sensitive   = true
}
