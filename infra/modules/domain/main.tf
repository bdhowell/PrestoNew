# The public domain: its Cloud DNS zone and the Cloud Run domain mappings for the
# apex and www. The domain must be verified in Google Search Console by an account
# that owns it before a mapping can be created; Terraform only reads mappings
# unless they change, so the deploy service account need not be an owner as long
# as they are left as they are.

locals {
  # Host label => record types its mapping asks for.
  hosts = {
    "@"   = ["A", "AAAA"]
    "www" = ["CNAME"]
  }
  fqdn = { for host in keys(local.hosts) : host => host == "@" ? var.domain : "${host}.${var.domain}" }
}

resource "google_dns_managed_zone" "this" {
  name        = var.zone_name
  dns_name    = "${var.domain}."
  description = var.domain
  visibility  = "public"

  lifecycle {
    prevent_destroy = true
  }
}

resource "google_cloud_run_domain_mapping" "this" {
  for_each = local.hosts

  location = var.region
  name     = local.fqdn[each.key]

  metadata {
    namespace = var.project_id
  }

  spec {
    route_name = var.service
  }

  lifecycle {
    # Recreating a mapping needs a verified domain owner and drops the certificate.
    prevent_destroy = true
    # Imported mappings report no certificate_mode (gcloud's default is automatic),
    # which the provider would otherwise treat as a change that forces replacement.
    ignore_changes = [metadata[0].annotations, spec[0].certificate_mode, spec[0].force_override]
  }
}

# The records each mapping's status asks for (Google's serving addresses).
resource "google_dns_record_set" "mapping" {
  for_each = { for pair in flatten([
    for host, types in local.hosts : [for type in types : { host = host, type = type }]
  ]) : "${pair.host} ${pair.type}" => pair }

  managed_zone = google_dns_managed_zone.this.name
  name         = "${local.fqdn[each.value.host]}."
  type         = each.value.type
  ttl          = 300
  rrdatas = [
    for record in google_cloud_run_domain_mapping.this[each.value.host].status[0].resource_records :
    record.rrdata if record.type == each.value.type
  ]
}

resource "google_dns_record_set" "txt" {
  count = length(var.txt_records) > 0 ? 1 : 0

  managed_zone = google_dns_managed_zone.this.name
  name         = "${var.domain}."
  type         = "TXT"
  ttl          = 300
  rrdatas      = [for value in var.txt_records : "\"${value}\""]
}

resource "google_dns_record_set" "extra" {
  for_each = var.extra_records

  managed_zone = google_dns_managed_zone.this.name
  name         = split(" ", each.key)[0] == "@" ? "${var.domain}." : "${split(" ", each.key)[0]}.${var.domain}."
  type         = split(" ", each.key)[1]
  ttl          = 300
  rrdatas      = each.value
}
