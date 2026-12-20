# RECON — Agent Responsibilities

All investigation agents use **strictly read-only tools** (`backend/app/agents/tools.py`) and exchange evidence via `IncidentContext`:

1. **Log Investigator (`log_investigator`)**: Queries `application_logs` correlated by `transaction_id` and `incident_id`.
2. **Database Investigator (`database_investigator`)**: Inspects `transactions` and `orders` tables for parity and duplicates.
3. **Kafka Investigator (`kafka_investigator`)**: Inspects `kafka_events` for failed publications or consumer group lag.
4. **Deployment Investigator (`deployment_investigator`)**: Inspects `deployment_history` for recent releases correlated with the incident window.
5. **Root Cause & Recovery Planning Specialist (`rca_recovery_planner`)**: Synthesizes verified facts vs. hypotheses into `ExplainableRCASchema` and creates a `PENDING` `Recovery` proposal.

The **Root Orchestrator (`recon_root_orchestrator`)** dynamically routes only relevant specialists per `incident_type`.
