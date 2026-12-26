output "name_servers" {
  description = "Set these as the domain's name servers at the registrar."
  value       = google_dns_managed_zone.this.name_servers
}
