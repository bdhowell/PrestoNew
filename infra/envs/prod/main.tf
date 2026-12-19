data "google_project" "this" {
  project_id = var.project_id
}

locals {
  # Cloud Run's deterministic URL: https://SERVICE-PROJECT_NUMBER.REGION.run.app
  default_url     = "https://${var.name}-${data.google_project.this.number}.${var.region}.run.app"
  public_base_url = coalesce(var.public_base_url, local.default_url)
}

module "network" {
  source = "../../modules/network"

  name   = var.name
  region = var.region
  cidr   = var.subnet_cidr
}

module "registry" {
  source = "../../modules/registry"

  name   = var.name
  region = var.region
}

module "storage" {
  source = "../../modules/storage"

  name   = "${var.project_id}-sources"
  region = var.region
}

module "sql" {
  source = "../../modules/sql"

  name     = "${var.name}-db"
  region   = var.region
  tier     = var.sql_tier
  database = var.name
  user     = var.name
}

module "redis" {
  source = "../../modules/redis_vm"

  name                          = "${var.name}-redis"
  project_id                    = var.project_id
  region                        = var.region
  zone                          = var.zone
  subnet_id                     = module.network.subnet_id
  ip_address                    = var.redis_ip
  network_tag                   = module.network.redis_tag
  dockerhub_repository_url      = module.registry.dockerhub_repository_url
  dockerhub_repository_name     = module.registry.dockerhub_repository_name
  dockerhub_repository_location = module.registry.dockerhub_repository_location
  redis_image_tag               = var.redis_image_tag
}

module "app" {
  source = "../../modules/app"

  name          = var.name
  project_id    = var.project_id
  region        = var.region
  cpu           = var.cpu
  memory        = var.memory
  concurrency   = var.concurrency
  max_instances = var.max_instances

  network_id          = module.network.network_id
  subnet_id           = module.network.subnet_id
  sql_connection_name = module.sql.connection_name
  sources_bucket      = module.storage.bucket
  database_url        = module.sql.database_url
  redis_url           = module.redis.redis_url

  env = merge(
    {
      PUBLIC_BASE_URL       = local.public_base_url
      GCS_BUCKET            = module.storage.bucket
      SESSION_BACKEND       = "redis"
      SESSION_COOKIE_SECURE = "true"
      MULTIPLE_SERVERS      = "TRUE"
      SYSTEM_PURGE_ENABLED  = "false"
    },
    var.app_env,
  )
  manual_secret_env    = var.manual_secret_env
  plan_service_account = var.plan_service_account
}

module "domain" {
  source = "../../modules/domain"
  count  = var.domain == null ? 0 : 1

  project_id    = var.project_id
  region        = var.region
  domain        = var.domain
  zone_name     = "posteralchemy"
  service       = module.app.service_name
  txt_records   = var.domain_txt_records
  extra_records = var.domain_extra_records
}
