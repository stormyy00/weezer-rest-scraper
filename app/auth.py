import jwt
import httpx
import time
import logging
from typing import Optional

from fastapi import Depends, HTTPException
from fastapi.security import HTTPBearer, HTTPAuthorizationCredentials

from app.config import Config

logger = logging.getLogger(__name__)

security = HTTPBearer(auto_error=False)

# JWKS cache
_jwks_cache: dict = {}
_jwks_cache_time: float = 0
_JWKS_CACHE_TTL = 3600  # 1 hour


async def _fetch_jwks() -> dict:
    """Fetch JWKS from Better Auth endpoint."""
    async with httpx.AsyncClient() as client:
        response = await client.get(Config.JWKS_URL)
        response.raise_for_status()
        return response.json()


async def get_jwks(force_refresh: bool = False) -> dict:
    """Fetch and cache JWKS from Better Auth."""
    global _jwks_cache, _jwks_cache_time

    if not force_refresh and _jwks_cache and (time.time() - _jwks_cache_time) < _JWKS_CACHE_TTL:
        return _jwks_cache

    try:
        _jwks_cache = await _fetch_jwks()
        _jwks_cache_time = time.time()
        logger.info("JWKS keys refreshed from %s", Config.JWKS_URL)
        return _jwks_cache
    except Exception as e:
        logger.error("Failed to fetch JWKS: %s", e)
        if _jwks_cache:
            return _jwks_cache
        raise HTTPException(status_code=503, detail="Unable to fetch signing keys")


def _get_signing_key(jwks: dict, kid: str):
    """Find the matching public key from JWKS by kid."""
    for key in jwks.get("keys", []):
        if key.get("kid") == kid:
            alg = key.get("alg", "EdDSA")
            if alg == "EdDSA":
                return jwt.algorithms.OKPAlgorithm.from_jwk(key), alg
            elif alg.startswith("RS"):
                return jwt.algorithms.RSAAlgorithm.from_jwk(key), alg
            elif alg.startswith("ES"):
                return jwt.algorithms.ECAlgorithm.from_jwk(key), alg
            else:
                raise HTTPException(status_code=500, detail=f"Unsupported algorithm: {alg}")
    return None, None


async def verify_token(
    credentials: Optional[HTTPAuthorizationCredentials] = Depends(security),
) -> dict:
    """FastAPI dependency to verify JWT bearer token.

    When AUTH_ENABLED is false, returns a bypass payload so all requests pass through.
    When AUTH_ENABLED is true, validates the JWT against Better Auth's JWKS public keys.
    """
    if not Config.AUTH_ENABLED:
        logger.debug("[AUTH] Auth disabled — bypassing token verification")
        return {"sub": "anonymous", "role": "admin"}

    if not credentials:
        logger.warning("[AUTH] Request rejected — no Authorization header")
        raise HTTPException(status_code=401, detail="Missing authorization header")

    token = credentials.credentials

    try:
        unverified_header = jwt.get_unverified_header(token)
        kid = unverified_header.get("kid")
        logger.info("[AUTH] Verifying token with kid=%s, alg=%s", kid, unverified_header.get("alg"))

        if not kid:
            logger.warning("[AUTH] Token rejected — missing kid in header")
            raise HTTPException(status_code=401, detail="Token missing kid header")

        # Try cached keys first
        jwks = await get_jwks()
        public_key, alg = _get_signing_key(jwks, kid)

        # If kid not found, refresh JWKS once (handles key rotation)
        if public_key is None:
            logger.info("[AUTH] kid=%s not in cache, refreshing JWKS...", kid)
            jwks = await get_jwks(force_refresh=True)
            public_key, alg = _get_signing_key(jwks, kid)

        if public_key is None:
            logger.warning("[AUTH] Token rejected — signing key not found for kid=%s", kid)
            raise HTTPException(status_code=401, detail="Signing key not found")

        payload = jwt.decode(
            token,
            public_key,
            algorithms=[alg],
            options={"verify_aud": False},
        )

        logger.info("[AUTH] Token verified — sub=%s, role=%s", payload.get("sub"), payload.get("role"))
        return payload

    except jwt.ExpiredSignatureError:
        logger.warning("[AUTH] Token rejected — expired")
        raise HTTPException(status_code=401, detail="Token expired")
    except jwt.InvalidTokenError as e:
        logger.warning("[AUTH] Token rejected — invalid: %s", e)
        raise HTTPException(status_code=401, detail=f"Invalid token: {e}")
    except HTTPException:
        raise
    except Exception as e:
        logger.error("[AUTH] Token verification failed unexpectedly: %s", e)
        raise HTTPException(status_code=401, detail="Token verification failed")


async def require_admin(payload: dict = Depends(verify_token)) -> dict:
    """FastAPI dependency: a verified token whose user has role 'admin'.

    Better Auth's JWT plugin puts the user object in the payload, so `role`
    is the same field weezer's admin middleware checks.
    """
    if payload.get("role") != "admin":
        logger.warning("[AUTH] Request rejected — sub=%s is not an admin", payload.get("sub"))
        raise HTTPException(status_code=403, detail="Admin role required")
    return payload
