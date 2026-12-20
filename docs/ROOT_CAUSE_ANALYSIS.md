# Root Cause Analysis (RCA)

RECON separates **signal correlation** from **diagnosis generation** so every root-cause finding is grounded in verifiable event and API evidence.

## Evidence Sources

1. **Projected Kafka Event Timeline**: Ordered sequence of `order.created`, `payment.*`, `shipment.*`, and `inventory.*` events keyed by `order_number` and `correlation_id`.
2. **AUREN Read-Only Diagnostics**: Live snapshot fetched from `GET /api/v1/internal/recovery/orders/{order_number}` via HMAC-authenticated service call.
3. **Runbook & Historical Incident RAG**: Context retrieved from `docs/runbooks/` and prior resolved incidents via `mcp/rag_server.py`.

## Deterministic Fallback vs. LLM Routing

- When `RECON_LLM_ROUTING_ENABLED=true` and valid credentials (`GEMINI_API_KEY` or `OPENROUTER_API_KEY`) are supplied, the ADK adapter synthesizes natural-language summaries alongside structured root-cause codes.
- When `RECON_LLM_ROUTING_ENABLED=false` (as verified in the Podman parity environment), RECON's deterministic RCA engine classifies failures (e.g., `SHIPMENT_DISPATCH_FAILURE`, `PAYMENT_CAPTURE_TIMEOUT`), attaches exact event/timestamp evidence, and proposes the matching bounded recovery action without external LLM calls.
