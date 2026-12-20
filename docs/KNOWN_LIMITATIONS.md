# Known Limitations

1. **External LLM Routing Disabled in Podman Parity Stack**: In the validated Podman deployment (`docs/FINAL_E2E_ACCEPTANCE_RESULTS.json`), `RECON_LLM_ROUTING_ENABLED=false` with no `OPENROUTER_API_KEY` or `GEMINI_API_KEY` configured; RECON runs in **deterministic fallback** mode. Live external LLM provider validation requires configuring valid provider keys.
2. **Skipped Environment-Conditional Tests**: 4 tests in the default backend integration suite and 9 tests in the full SQLite suite are skipped when external live provider keys or optional runtime services are absent.
3. **Bounded Action Allowlist**: Only explicitly implemented recovery actions (such as `shipment.retried` via AUREN's internal recovery API) are supported; arbitrary ad-hoc mutations are intentionally prohibited.
4. **Licensing**: Repository licensing (`LICENSE`) is currently undecided pending final owner selection.
