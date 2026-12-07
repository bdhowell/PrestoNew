# Smallest practical Cloud SQL for PostgreSQL. Reached only through the Cloud SQL
# connector (Cloud Run's /cloudsql socket mount, or cloud-sql-proxy for admin):
# public IP with no authorized networks and connector-only client certificates.

resource "google_sql_database_instance" "this" {
  name                = var.name
  region              = var.region
  database_version    = var.database_version
  deletion_protection = true

  settings {
    # Enterprise Plus (the default for PostgreSQL 16+) does not offer shared-core tiers.
    edition           = "ENTERPRISE"
    tier              = var.tier
    availability_type = "ZONAL"

    disk_type             = "PD_SSD"
    disk_size             = 10
    disk_autoresize       = true
    disk_autoresize_limit = var.disk_autoresize_limit

    deletion_protection_enabled = true

    ip_configuration {
      ipv4_enabled = true
      ssl_mode     = "TRUSTED_CLIENT_CERTIFICATE_REQUIRED"
    }

    backup_configuration {
      enabled                        = true
      start_time                     = "08:00" # UTC
      point_in_time_recovery_enabled = false

      backup_retention_settings {
        retained_backups = 7
      }
    }

    maintenance_window {
      day          = 7 # Sunday
      hour         = 9 # UTC
      update_track = "stable"
    }

    insights_config {
      query_insights_enabled = true
    }
  }
}

resource "google_sql_database" "app" {
  name     = var.database
  instance = google_sql_database_instance.this.name
}

# Alphanumeric so it can be embedded in a connection URL unescaped.
resource "random_password" "app" {
  length  = 32
  special = false
}

# Built-in users created through the API are members of cloudsqlsuperuser,
# which can CREATE EXTENSION vector. The app owns the schema it creates.
resource "google_sql_user" "app" {
  name            = var.user
  instance        = google_sql_database_instance.this.name
  password        = random_password.app.result
  deletion_policy = "ABANDON"
}
