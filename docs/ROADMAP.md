# Roadmap

Planned future enhancements for **RECON (`recon-autonomous-recovery-platform`)**:

1. **Additional Bounded Recovery Actions**: Expand allowlisted remediations beyond shipment retries (e.g., automated payment capture reconciliation and inventory reservation release workflows).
2. **Live Multi-Provider LLM Validation in CI**: Add gated staging validation for Gemini and OpenRouter routing alongside deterministic fallback regression tests.
3. **Multi-Merchant Isolation**: Extend tenant/merchant scoping across Kafka topics, service tokens, and operator RBAC.
4. **OpenTelemetry Tracing**: Propagate `correlation_id` spans end-to-end across AUREN outbox, Kafka broker, RECON worker, and recovery executor.
5. **License Finalization**: Publish an explicit `LICENSE` file once confirmed by the repository owner.
