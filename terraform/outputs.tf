output "service_url" {
  description = "HTTPS endpoint of the deployed MediBridge ADK service."
  value       = google_cloud_run_v2_service.medibridge_service.uri
}

output "runtime_service_account" {
  description = "Service account email bound to the MediBridge runtime."
  value       = google_service_account.medibridge_agent_sa.email
}

output "firestore_database_name" {
  description = "Firestore Native database storing persistent redacted session state."
  value       = google_firestore_database.medibridge_session_store.name
}
