"""Authenticated HTTP client for RECON -> AUREN internal recovery and verification APIs."""

import httpx

from backend.app.config import settings


class AurenClientError(Exception):
    def __init__(self, status_code: int, message: str):
        super().__init__(message)
        self.status_code = status_code
        self.message = message


class AurenTimeoutError(AurenClientError):
    def __init__(self, message: str = "AUREN recovery request timed out; outcome uncertain."):
        super().__init__(504, message)


class AurenUnavailableError(AurenClientError):
    def __init__(self, message: str = "AUREN service is currently unavailable."):
        super().__init__(503, message)


class AurenRecoveryClient:
    """Service-to-service client calling AUREN /api/v1/internal/recovery/*."""

    def _base_url(self) -> str:
        url = (settings.auren_api_url or "").strip().rstrip("/")
        if not url:
            raise AurenUnavailableError("RECON_AUREN_API_URL is not configured.")
        return url

    def _headers(self, *, idempotency_key: str | None = None, correlation_id: str | None = None) -> dict[str, str]:
        token = (settings.auren_service_token or "").strip()
        headers = {
            "X-Service-Token": token,
            "Content-Type": "application/json",
        }
        if idempotency_key:
            headers["X-Idempotency-Key"] = idempotency_key
        if correlation_id:
            headers["X-Correlation-ID"] = correlation_id
        return headers

    def _post(self, path: str, payload: dict, *, idempotency_key: str, correlation_id: str | None) -> dict:
        url = f"{self._base_url()}{path}"
        try:
            with httpx.Client(timeout=settings.auren_request_timeout) as client:
                resp = client.post(
                    url,
                    json=payload,
                    headers=self._headers(idempotency_key=idempotency_key, correlation_id=correlation_id),
                )
        except httpx.TimeoutException as exc:
            raise AurenTimeoutError(f"AUREN request to {path} timed out.") from exc
        except httpx.RequestError as exc:
            raise AurenUnavailableError(f"AUREN unreachable at {path}: {exc}") from exc

        if resp.status_code >= 500:
            raise AurenUnavailableError(f"AUREN returned HTTP {resp.status_code}.")
        if resp.status_code >= 400:
            detail = resp.text
            try:
                detail = resp.json().get("detail", detail)
            except Exception:
                pass
            raise AurenClientError(resp.status_code, str(detail))
        return resp.json()

    def reconstruct_order(self, payload: dict, *, idempotency_key: str, correlation_id: str | None = None) -> dict:
        return self._post(
            "/api/v1/internal/recovery/reconstruct-order",
            payload,
            idempotency_key=idempotency_key,
            correlation_id=correlation_id,
        )

    def release_inventory(self, payload: dict, *, idempotency_key: str, correlation_id: str | None = None) -> dict:
        return self._post(
            "/api/v1/internal/recovery/release-inventory",
            payload,
            idempotency_key=idempotency_key,
            correlation_id=correlation_id,
        )

    def retry_shipment(self, payload: dict, *, idempotency_key: str, correlation_id: str | None = None) -> dict:
        return self._post(
            "/api/v1/internal/recovery/retry-shipment",
            payload,
            idempotency_key=idempotency_key,
            correlation_id=correlation_id,
        )

    def verify_order(self, merchant_reference: str, *, correlation_id: str | None = None) -> dict:
        url = f"{self._base_url()}/api/v1/internal/recovery/verify/{merchant_reference}"
        try:
            with httpx.Client(timeout=settings.auren_request_timeout) as client:
                resp = client.get(url, headers=self._headers(correlation_id=correlation_id))
        except httpx.TimeoutException as exc:
            raise AurenTimeoutError("AUREN verification request timed out.") from exc
        except httpx.RequestError as exc:
            raise AurenUnavailableError(f"AUREN verification unreachable: {exc}") from exc

        if resp.status_code >= 500:
            raise AurenUnavailableError(f"AUREN verification returned HTTP {resp.status_code}.")
        if resp.status_code >= 400:
            raise AurenClientError(resp.status_code, resp.text)
        return resp.json()


auren_recovery_client = AurenRecoveryClient()
