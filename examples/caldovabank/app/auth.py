"""Authorize behind App Service's IP restrictions or required Entra authentication."""
import base64
import binascii
import json
import os
from uuid import UUID

from fastapi import Depends, HTTPException, Request


def operator(request: Request):
    mode = os.environ.get("APP_ACCESS_MODE")
    if mode == "ip-restricted":
        return "ip-restricted-demo"
    if mode == "public-demo":
        if os.environ.get("BANK_ENVIRONMENT") != "orcas-pmteam":
            raise HTTPException(503, "Public demo access is not approved for this environment")
        return "public-orcas-demo"
    if mode != "entra":
        raise HTTPException(503, "Restricted deployment is not configured")
    allowed = os.environ.get("APP_ALLOWED_OBJECT_ID", "")
    tenant = os.environ.get("APP_TENANT_ID", "")
    try:
        UUID(allowed)
        UUID(tenant)
    except ValueError:
        raise HTTPException(503, "Entra operator restriction is not configured") from None
    if os.environ.get("WEBSITE_AUTH_ENABLED", "").lower() != "true":
        raise HTTPException(503, "Required App Service authentication is not configured")
    # EasyAuth validates tokens and replaces these headers before proxying to Python.
    encoded = request.headers.get("x-ms-client-principal", "")
    if (request.headers.get("x-ms-client-principal-idp") != "aad"
            or request.headers.get("x-ms-client-principal-id") != allowed
            or not encoded or len(encoded) > 65536):
        raise HTTPException(403, "Operator sign-in required")
    try:
        principal = json.loads(base64.b64decode(encoded, validate=True))
    except (ValueError, binascii.Error, UnicodeDecodeError):
        raise HTTPException(403, "Invalid authenticated principal") from None
    if not isinstance(principal, dict) or principal.get("auth_typ") != "aad":
        raise HTTPException(403, "Microsoft Entra sign-in required")
    claims = principal.get("claims")
    if not isinstance(claims, list) or any(
        not isinstance(claim, dict) or not isinstance(claim.get("typ"), str)
        or not isinstance(claim.get("val"), str) for claim in claims
    ):
        raise HTTPException(403, "Invalid authenticated claims")
    for names, expected in (
        ({"oid", "http://schemas.microsoft.com/identity/claims/objectidentifier"}, allowed),
        ({"tid", "http://schemas.microsoft.com/identity/claims/tenantid"}, tenant),
    ):
        values = [claim["val"] for claim in claims if claim["typ"] in names]
        if not values or any(value != expected for value in values):
            raise HTTPException(403, "Operator or tenant denied")
    return allowed


def mutation_operator(request: Request, oid=Depends(operator)):
    expected = os.environ.get("APP_ORIGIN")
    if not expected or request.headers.get("origin") != expected:
        raise HTTPException(403, "Origin denied")
    if request.headers.get("sec-fetch-site") not in (None, "same-origin"):
        raise HTTPException(403, "Cross-site request denied")
    if request.headers.get("x-caldova-control") != "1":
        raise HTTPException(403, "Control request header required")
    return oid
