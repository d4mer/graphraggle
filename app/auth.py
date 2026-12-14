from fastapi import Header, HTTPException
import hmac

from .config import settings


def require_bearer(authorization: str | None = Header(default=None)) -> None:
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(status_code=401, detail="Missing bearer token")
    token = authorization.removeprefix("Bearer ").strip()
    if token != settings.rag_api_key:
        raise HTTPException(status_code=401, detail="Invalid bearer token")


def require_gate_token(authorization: str | None = Header(default=None)) -> None:
    """Gate auth for POST /internal/rerank - a different secret from RAG_API_KEY, on purpose.

    The caller is LightRAG's rerank binding, which sends `RERANK_BINDING_API_KEY` as this
    header (lightrag/rerank.py:281-283), so on a host with the gate on, that variable and
    `RERANK_GATE_TOKEN` hold the same value and neither is the reranker's own key.

    Disabled gate -> 404, not 401: the endpoint does not exist on that host.
    Enabled but unconfigured -> 401, and it stays that way until someone configures a
    token. There is no unauthenticated path: the gateway's port is published to the host,
    so an open rerank relay would let anything outside the compose network spend macbookm1.
    """
    if not settings.rerank_gate_enabled:
        raise HTTPException(status_code=404, detail="Not found")
    expected = settings.rerank_gate_token
    if not expected:
        raise HTTPException(status_code=401, detail="Rerank gate token is not configured")
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(status_code=401, detail="Missing bearer token")
    presented = authorization.removeprefix("Bearer ").strip()
    if not hmac.compare_digest(presented, expected):
        raise HTTPException(status_code=401, detail="Invalid bearer token")