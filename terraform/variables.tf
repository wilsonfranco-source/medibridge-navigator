variable "project_id" {
  description = "Google Cloud project ID hosting the MediBridge ADK agent."
  type        = string
}

variable "region" {
  description = "Primary Google Cloud region for Vertex AI, Cloud Run, and Firestore."
  type        = string
  default     = "us-central1"
}

variable "service_name" {
  description = "Cloud Run service and OpenTelemetry service identifier."
  type        = string
  default     = "medibridge-community-navigator"
}

variable "container_image" {
  description = "Artifact Registry container URI built for the MediBridge ADK service."
  type        = string
  default     = "us-central1-docker.pkg.dev/example-project/medibridge/navigator:latest"
}

variable "firestore_collection" {
  description = "Firestore collection storing redacted patient navigation session state."
  type        = string
  default     = "medibridge_patient_sessions"
}
