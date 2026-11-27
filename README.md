# MediBridge Community Navigator (`medibridge-navigator`)

**Track:** *Agents for Good — Community Healthcare Navigation & Public Health Grant Access*  
**Framework:** [Google Agent Development Kit (ADK) for Python](https://google.github.io/adk-docs/) (`google-adk`)

> **Synthetic Safety & Clinical Boundary Disclaimer:**  
> This repository is a **100% synthetic open-source reference project** containing strictly fictional clinics, synthetic public health grant rules, and non-clinical triage protocols. It contains **zero real patient PII/PHI, zero proprietary data, and zero hardcoded credentials**, and never issues medical diagnoses or prescriptions.

---

## 1. Problem & Solution Overview

Underserved community members frequently struggle across fragmented systems to:
1. Understand how urgently non-emergency symptoms should be evaluated,
2. Calculate eligibility for sliding-scale or full-coverage community health grants, and
3. Locate nearby clinics that support their preferred language and accept their subsidy voucher—all without exposing sensitive personal identifiers in application logs.

**MediBridge Community Navigator** solves this with a governed **Multi-Agent ADK Architecture** featuring strategic **Flash/Pro Model Routing**, **Human-in-the-Loop (HITL)** approval stops for priority clinical referrals and grant disbursements, **OpenTelemetry** distributed tracing, **Intent vs. Outcome** structured JSON audit logging, active **PII Redaction** (Google Cloud Sensitive Data Protection / DLP + deterministic regex scrubbing), **History Compaction**, and **Asynchronous Persistent Memory** backed by Firestore / SQLite vector recall.

---

## 2. Multi-Agent Architecture

```mermaid
flowchart TD
    User["Community Member / Coordinator"] --> GuardIn["MediBridgeGovernancePlugin (before_model_callback: Compaction + Injection Guardrail)"]
    GuardIn --> Coord["medibridge_care_coordinator (gemini-2.5-flash)"]

    Coord -->|"Fast slot & directory lookups"| Concierge["clinic_concierge_agent (gemini-2.5-flash)"]
    Coord -->|"Symptom triage, grants & referrals"| Pipeline["comprehensive_care_pipeline (SequentialAgent)"]

    subgraph SequentialPro["Pro-Tier Reasoning Pipeline (gemini-2.5-pro)"]
        Triage["1. clinical_triage_agent"] --> Subsidy["2. subsidy_eligibility_agent"]
        Subsidy --> Critic["3. care_plan_critic_agent (Self-Eval)"]
    end

    Pipeline --> Triage
    Concierge --> ToolPre["before_tool_callback (OpenTelemetry Span + JSON INTENT Log)"]
    Subsidy --> ToolPre
    Triage --> ToolPre

    ToolPre -->|"High-stakes referral / voucher"| HITL["HumanApprovalGate (ADK request_confirmation + HMAC Token)"]
    ToolPre -->|"Read / deterministic calculation"| Tools["Domain Tools (Strict Pydantic Schemas + Guided Error Recovery)"]
    HITL --> Tools

    Tools --> ToolPost["after_tool_callback (JSON OUTCOME Log + PII Redaction)"]
    ToolPost --> GuardOut["after_model_callback (Clinical Non-Diagnosis Self-Eval)"]
    GuardOut --> AsyncMem["after_agent_callback (Async Background Memory Consolidation -> Firestore / SQLite)"]
```

---

## 3. AgentOps Engineering Highlights (19/19 Criteria Coverage)

| Category | Engineering Capability | Implementation Location |
| :--- | :--- | :--- |
| **1. Tool & Interface Design** | Comprehensive Google-style docstrings (`Args` & `Returns`) | `medibridge_agent/tools/*.py` |
| | Highly specific domain tool naming (`evaluate_symptom_urgency_protocol`, `verify_community_subsidy_eligibility`, `submit_subsidy_preauthorization_request`, `search_regional_clinic_slots`, `confirm_priority_specialist_referral`) | `medibridge_agent/tools/*.py` |
| | Strict Pydantic v2 input & output JSON schemas (`extra="forbid"`) | `medibridge_agent/schemas.py` |
| | Guided error handling returning `recovery_instructions` & `suggested_next_tool` | `medibridge_agent/schemas.py`, `medibridge_agent/tools/*.py` |
| **2. Context & Memory** | Robust System Constitution (persona, clinical boundaries, red flags, HITL rules) | `medibridge_agent/prompts.py` |
| | History compaction via ADK `EventsCompactionConfig`, `ContextCacheConfig`, & `TokenWindowCompactor` | `medibridge_agent/memory/compaction.py`, `medibridge_agent/agent.py` |
| | Persistent session & semantic vector state (Firestore Native + local SQLite cosine vector store) | `medibridge_agent/memory/persistent_store.py` |
| | Non-blocking background memory consolidation (`asyncio.create_task` + `asyncio.to_thread`) | `medibridge_agent/memory/async_consolidator.py` |
| **3. Orchestration & Logic** | Proven ADK multi-agent patterns (`Coordinator` + `SequentialAgent`) | `medibridge_agent/agent.py` |
| | Strategic model routing (`gemini-2.5-flash` for routing/lookup, `gemini-2.5-pro` for clinical/policy planning) | `medibridge_agent/agent.py` (`select_model_for_task_complexity`) |
| | Security & clinical self-evaluation guardrails (`MediBridgeGovernancePlugin` extending `BasePlugin`) | `medibridge_agent/guardrails/policy_plugin.py` |
| | Explicit Human-in-the-Loop stops (`ToolContext.request_confirmation` + signed HMAC gate) | `medibridge_agent/guardrails/hitl.py` |
| **4. Observability & Tracing** | Structured JSON logging (`python-json-logger`, zero `print()` statements) | `medibridge_agent/observability/structured_logger.py` |
| | Explicit **Intent** (`before_tool_callback`) vs. **Outcome** (`after_tool_callback`) capture | `medibridge_agent/observability/structured_logger.py`, `policy_plugin.py` |
| | Distributed tracing with **OpenTelemetry** & `CloudTraceSpanExporter` | `medibridge_agent/observability/tracing.py` |
| | Active **PII Redaction** via Google Cloud Sensitive Data Protection (`google-cloud-dlp`) + regex scrubbing | `medibridge_agent/observability/pii_redactor.py` |
| **5. Infrastructure & CI/CD** | Automated evaluation harness & ADK `EvalSet` golden dataset | `tests/eval/golden_dataset.json`, `tests/eval/medibridge.evalset.json`, `tests/test_evaluation_harness.py` |
| | Infrastructure as Code (**Terraform**) provisioning Cloud Run, Firestore, DLP, Trace, & IAM | `terraform/main.tf`, `terraform/variables.tf`, `.github/workflows/agentops-ci.yml` |
| | Zero hardcoded keys; runtime secret injection via **Google Cloud Secret Manager** | `medibridge_agent/config.py`, `terraform/main.tf` |

---

## 4. Quickstart & Agent CLI (`adk`) Usage

### Local Environment Setup

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install --upgrade pip
pip install -r requirements.txt
cp .env.example .env
```

### Running with the Google ADK CLI (`adk`)

Launch the interactive ADK Developer Web UI (inspecting multi-agent sub-transfers, tool calls, state, and traces):

```bash
adk web .
```

Run an interactive terminal session directly against the root coordinator agent:

```bash
adk run medibridge_agent
```

Start the production-ready FastAPI ADK server locally:

```bash
adk api_server --host 0.0.0.0 --port 8080 .
```

### Automated Evaluation Suite (`pytest` & `adk eval`)

Run the deterministic unit tests, AgentOps rubric assertions, end-to-end `InMemoryRunner` lifecycle tests, and static golden dataset regression suite (no API key required):

```bash
pytest -v
```

Run live trajectory & response evaluation using the ADK CLI against the golden `EvalSet` once authenticated with Vertex AI (`gcloud auth application-default login`):

```bash
adk eval medibridge_agent tests/eval/medibridge.evalset.json
```

---

## 5. Cloud Deployment via ADK CLI & Terraform IaC

### Option A: Provision Infrastructure with Terraform (Recommended for Production)

1. Authenticate with Google Cloud and store the HITL signing secret in **Secret Manager** (never in source code):

```bash
gcloud auth application-default login
printf "your-strong-random-signing-secret" | \
  gcloud secrets create medibridge-hitl-webhook-signing-key --data-file=-
```

2. Build & push the container image or deploy via Terraform:

```bash
cd terraform
terraform init
terraform plan -var="project_id=${GOOGLE_CLOUD_PROJECT}" -var="region=us-central1"
terraform apply -var="project_id=${GOOGLE_CLOUD_PROJECT}" -var="region=us-central1"
```

### Option B: Direct Managed Deployment with ADK CLI (`adk deploy`)

Deploy directly to **Cloud Run** or **Vertex AI Agent Engine** using the ADK CLI:

```bash
# Deploy to Google Cloud Run
adk deploy cloud_run \
  --project="${GOOGLE_CLOUD_PROJECT}" \
  --region="us-central1" \
  --service_name="medibridge-community-navigator" \
  medibridge_agent

# Or deploy to Vertex AI Agent Engine
adk deploy agent_engine \
  --project="${GOOGLE_CLOUD_PROJECT}" \
  --region="us-central1" \
  --staging_bucket="gs://${GOOGLE_CLOUD_PROJECT}-adk-staging" \
  medibridge_agent
```
