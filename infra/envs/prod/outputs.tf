output "service_url" {
  value = module.app.service_uri
}

output "public_base_url" {
  value = local.public_base_url
}

output "image_repository" {
  description = "Push application images here."
  value       = "${module.registry.app_repository_url}/${var.name}"
}

output "migrate_job" {
  value = module.app.job_name
}

output "sql_connection_name" {
  description = "For cloud-sql-proxy."
  value       = module.sql.connection_name
}

output "sources_bucket" {
  value = module.storage.bucket
}

output "redis_instance" {
  value = "${module.redis.instance_name} (${module.redis.zone})"
}

output "domain_name_servers" {
  value = one(module.domain[*].name_servers)
}
