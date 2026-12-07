# Private network shared by Cloud Run (Direct VPC egress) and the Redis VM.
# No NAT or connector: Cloud Run sends only private-range traffic into the VPC,
# and the Redis VM reaches Google APIs via Private Google Access.

resource "google_compute_network" "this" {
  name                    = var.name
  auto_create_subnetworks = false
  routing_mode            = "REGIONAL"
}

resource "google_compute_subnetwork" "this" {
  name                     = "${var.name}-${var.region}"
  region                   = var.region
  network                  = google_compute_network.this.id
  ip_cidr_range            = var.cidr
  private_ip_google_access = true
}

resource "google_compute_firewall" "redis" {
  name        = "${var.name}-allow-redis"
  network     = google_compute_network.this.id
  direction   = "INGRESS"
  priority    = 1000
  description = "Redis from the subnet (Cloud Run Direct VPC egress) only."

  source_ranges = [var.cidr]
  target_tags   = [var.redis_tag]

  allow {
    protocol = "tcp"
    ports    = ["6379"]
  }
}

resource "google_compute_firewall" "iap_ssh" {
  name        = "${var.name}-allow-iap-ssh"
  network     = google_compute_network.this.id
  direction   = "INGRESS"
  priority    = 1000
  description = "SSH via Identity-Aware Proxy TCP forwarding only."

  source_ranges = ["35.235.240.0/20"]
  target_tags   = [var.redis_tag]

  allow {
    protocol = "tcp"
    ports    = ["22"]
  }
}
