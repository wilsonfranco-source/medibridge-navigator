# ==============================================================================
# MediBridge Community Navigator - Infrastructure as Code (Terraform)
# Provisions least-privilege IAM, Secret Manager, Firestore persistent memory,
# Sensitive Data Protection (Cloud DLP), Cloud Trace, and Cloud Run ADK hosting.
# ==============================================================================

locals {
  required_apis = [
    "aiplatform.googleapis.com",
    "run.googleapis.com",
    "firestore.googleapis.com",
    "secretmanager.googleapis.com",
    "dlp.googleapis.com",
    "cloudtrace.googleapis.com",
    "logging.googleapis.com",
    "discoveryengine.googleapis.com",
  ]
}

resource "google_project_service" "enabled_apis" {
  for_each           = toset(local.required_apis)
  project            = var.project_id
  service            = each.value
  disable_on_destroy = false
}

# Dedicated least-privilege runtime identity for the ADK Agent
resource "google_service_account" "medibridge_agent_sa" {
  account_id   = "medibridge-agent-sa"
  display_name = "MediBridge Community Navigator ADK Runtime Service Account"
}

locals {
  agent_iam_roles = [
    "roles/aiplatform.user",
    "roles/datastore.user",
    "roles/dlp.user",
    "roles/cloudtrace.agent",
    "roles/logging.logWriter",
    "roles/discoveryengine.viewer",
  ]
}

resource "google_project_iam_member" "agent_roles" {
  for_each = toset(local.agent_iam_roles)
  project  = var.project_id
  role     = each.value
  member   = "serviceAccount:${google_service_account.medibridge_agent_sa.email}"

  depends_on = [google_project_service.enabled_apis]
}

# Secure Secret Manager containers (secret versions populated out-of-band via CI/gcloud)
resource "google_secret_manager_secret" "hitl_webhook_signing_key" {
  secret_id = "medibridge-hitl-webhook-signing-key"

  replication {
    auto {}
  }

  depends_on = [google_project_service.enabled_apis]
}

resource "google_secret_manager_secret_iam_member" "agent_secret_accessor" {
  secret_id = google_secret_manager_secret.hitl_webhook_signing_key.id
  role      = "roles/secretmanager.secretAccessor"
  member    = "serviceAccount:${google_service_account.medibridge_agent_sa.email}"
}

# Persistent Session & Vector Memory Database (Firestore Native)
resource "google_firestore_database" "medibridge_session_store" {
  project                     = var.project_id
  name                        = "medibridge-sessions"
  location_id                 = var.region
  type                        = "FIRESTORE_NATIVE"
  concurrency_mode            = "OPTIMISTIC"
  app_engine_integration_mode = "DISABLED"

  depends_on = [google_project_service.enabled_apis]
}

# Cloud Run v2 Service hosting the ADK API Server (`adk api_server`)
resource "google_cloud_run_v2_service" "medibridge_service" {
  name     = var.service_name
  location = var.region
  ingress  = "INGRESS_TRAFFIC_ALL"

  template {
    service_account = google_service_account.medibridge_agent_sa.email

    scaling {
      min_instance_count = 0
      max_instance_count = 5
    }

    containers {
      image = var.container_image

      ports {
        container_port = 8080
      }

      env {
        name  = "GOOGLE_CLOUD_PROJECT"
        value = var.project_id
      }
      env {
        name  = "GOOGLE_CLOUD_LOCATION"
        value = var.region
      }
      env {
        name  = "GOOGLE_GENAI_USE_VERTEXAI"
        value = "TRUE"
      }
      env {
        name  = "MEDIBRIDGE_ENABLE_CLOUD_PERSISTENCE"
        value = "true"
      }
      env {
        name  = "MEDIBRIDGE_ENABLE_CLOUD_TRACE"
        value = "true"
      }
      env {
        name  = "MEDIBRIDGE_ENABLE_CLOUD_DLP"
        value = "true"
      }
      env {
        name  = "MEDIBRIDGE_FIRESTORE_COLLECTION"
        value = var.firestore_collection
      }
      env {
        name = "MEDIBRIDGE_WEBHOOK_SIGNING_SECRET"
        value_source {
          secret_key_ref {
            secret  = google_secret_manager_secret.hitl_webhook_signing_key.secret_id
            version = "latest"
          }
        }
      }
    }
  }

  depends_on = [
    google_firestore_database.medibridge_session_store,
    google_secret_manager_secret_iam_member.agent_secret_accessor,
  ]
}
