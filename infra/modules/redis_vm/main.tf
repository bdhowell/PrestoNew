# Redis 7 on a free-tier e2-micro (Container-Optimized OS), private IP only.
# Patching: bump var.redis_image_tag and/or replace the VM to pick up a new COS
# image (see infra/README.md). Data survives on the separate persistent disk.

locals {
  data_device = "redis-data"
  image       = "${var.dockerhub_repository_url}/library/redis:${var.redis_image_tag}"
}

resource "google_service_account" "redis" {
  account_id   = "${var.name}-vm"
  display_name = "Redis VM"
}

resource "google_project_iam_member" "redis" {
  for_each = toset([
    "roles/logging.logWriter",
    "roles/monitoring.metricWriter",
  ])

  project = var.project_id
  role    = each.value
  member  = "serviceAccount:${google_service_account.redis.email}"
}

resource "google_artifact_registry_repository_iam_member" "redis_pull" {
  repository = var.dockerhub_repository_name
  location   = var.dockerhub_repository_location
  role       = "roles/artifactregistry.reader"
  member     = "serviceAccount:${google_service_account.redis.email}"
}

resource "random_password" "redis" {
  length  = 40
  special = false
}

resource "google_secret_manager_secret" "password" {
  secret_id = "${var.name}-password"

  replication {
    auto {}
  }
}

resource "google_secret_manager_secret_version" "password" {
  secret      = google_secret_manager_secret.password.id
  secret_data = random_password.redis.result
}

resource "google_secret_manager_secret_iam_member" "redis_password" {
  secret_id = google_secret_manager_secret.password.id
  role      = "roles/secretmanager.secretAccessor"
  member    = "serviceAccount:${google_service_account.redis.email}"
}

resource "google_compute_address" "redis" {
  name         = var.name
  region       = var.region
  subnetwork   = var.subnet_id
  address_type = "INTERNAL"
  address      = var.ip_address
}

data "google_compute_image" "cos" {
  family  = "cos-stable"
  project = "cos-cloud"
}

resource "google_compute_disk" "data" {
  name = "${var.name}-data"
  zone = var.zone
  type = "pd-standard"
  size = var.data_disk_gb

  lifecycle {
    prevent_destroy = true
  }
}

resource "google_compute_instance" "redis" {
  name         = var.name
  zone         = var.zone
  machine_type = "e2-micro"
  tags         = [var.network_tag]

  allow_stopping_for_update = true

  boot_disk {
    initialize_params {
      image = data.google_compute_image.cos.self_link
      type  = "pd-standard"
      size  = 10
    }
  }

  attached_disk {
    source      = google_compute_disk.data.id
    device_name = local.data_device
  }

  network_interface {
    subnetwork = var.subnet_id
    network_ip = google_compute_address.redis.address
    # No access_config: no external IP.
  }

  service_account {
    email  = google_service_account.redis.email
    scopes = ["cloud-platform"]
  }

  shielded_instance_config {
    enable_secure_boot          = true
    enable_vtpm                 = true
    enable_integrity_monitoring = true
  }

  scheduling {
    automatic_restart   = true
    on_host_maintenance = "MIGRATE"
  }

  metadata = {
    enable-oslogin         = "TRUE"
    google-logging-enabled = "true"
    # The VM has no internet route; updates arrive by replacing the VM.
    cos-update-strategy = "update_disabled"
    user-data = templatefile("${path.module}/cloud-init.yaml.tftpl", {
      project         = var.project_id
      password_secret = google_secret_manager_secret.password.secret_id
      registry_host   = split("/", var.dockerhub_repository_url)[0]
      image           = local.image
      data_device     = local.data_device
      maxmemory       = var.maxmemory
    })
  }

  lifecycle {
    # A new COS release must not silently recreate the VM; replace deliberately.
    ignore_changes = [boot_disk[0].initialize_params[0].image]
  }

  depends_on = [
    google_secret_manager_secret_version.password,
    google_secret_manager_secret_iam_member.redis_password,
    google_artifact_registry_repository_iam_member.redis_pull,
  ]
}
