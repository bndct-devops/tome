"""A minimal OpenID Connect provider for the SSO end-to-end tests (sso.spec.ts).

It always has a signed-in person, so /authorize answers at once, the way a
provider does when the browser already holds a session there. The person and
the provider's behaviour are set with POST /_control.

Run: python e2e/mock_idp.py <port>
"""
import asyncio
import base64
import secrets
import sys
import time

import uvicorn
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, RedirectResponse
from jose import jwt

PORT = int(sys.argv[1])
ISSUER = f"http://127.0.0.1:{PORT}"

_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
PRIVATE_PEM = _key.private_bytes(
    serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
).decode()


def _b64(n: int) -> str:
    return base64.urlsafe_b64encode(n.to_bytes((n.bit_length() + 7) // 8, "big")).rstrip(b"=").decode()


_pub = _key.public_key().public_numbers()
PUBLIC_JWK = {"kty": "RSA", "kid": "k1", "use": "sig", "alg": "RS256", "n": _b64(_pub.n), "e": _b64(_pub.e)}

DEFAULT_PERSON = {"sub": "u-ada", "preferred_username": "ada", "email": "ada@example.test",
                  "email_verified": True, "groups": []}
state = {
    "person": dict(DEFAULT_PERSON),
    "delay": 0.0,          # seconds /authorize waits before it answers
    "deny": False,         # /authorize answers error=access_denied
    "authorize_hits": 0,   # how often a browser was sent here
}
codes: dict[str, dict] = {}

app = FastAPI()


@app.get("/.well-known/openid-configuration")
def discovery():
    return {
        "issuer": ISSUER,
        "authorization_endpoint": f"{ISSUER}/authorize",
        "token_endpoint": f"{ISSUER}/token",
        "userinfo_endpoint": f"{ISSUER}/userinfo",
        "jwks_uri": f"{ISSUER}/jwks",
        "response_types_supported": ["code"],
        "subject_types_supported": ["public"],
        "id_token_signing_alg_values_supported": ["RS256"],
        "code_challenge_methods_supported": ["S256"],
        "token_endpoint_auth_methods_supported": ["client_secret_basic", "client_secret_post"],
    }


@app.get("/jwks")
def jwks():
    return {"keys": [PUBLIC_JWK]}


@app.get("/authorize")
async def authorize(request: Request):
    q = request.query_params
    state["authorize_hits"] += 1
    if state["delay"]:
        await asyncio.sleep(state["delay"])
    sep = "&" if "?" in q["redirect_uri"] else "?"
    if state["deny"]:
        return RedirectResponse(f"{q['redirect_uri']}{sep}error=access_denied&state={q['state']}", 302)
    code = secrets.token_urlsafe(16)
    codes[code] = {"nonce": q.get("nonce"), "client_id": q["client_id"], "person": dict(state["person"])}
    return RedirectResponse(f"{q['redirect_uri']}{sep}code={code}&state={q['state']}", 302)


@app.post("/token")
async def token(request: Request):
    form = await request.form()
    grant = codes.pop(str(form.get("code")), None)
    if grant is None:
        return JSONResponse({"error": "invalid_grant"}, status_code=400)
    now = int(time.time())
    claims = {"iss": ISSUER, "aud": grant["client_id"], "iat": now, "exp": now + 300, **grant["person"]}
    if grant["nonce"]:
        claims["nonce"] = grant["nonce"]
    id_token = jwt.encode(claims, PRIVATE_PEM, algorithm="RS256", headers={"kid": "k1"})
    return {"access_token": secrets.token_urlsafe(16), "token_type": "Bearer", "expires_in": 300,
            "id_token": id_token}


@app.get("/userinfo")
def userinfo():
    return state["person"]


@app.post("/_control")
async def control(request: Request):
    body = await request.json()
    if body.get("reset"):
        state.update(person=dict(DEFAULT_PERSON), delay=0.0, deny=False, authorize_hits=0)
    for k in ("person", "delay", "deny"):
        if k in body:
            state[k] = body[k]
    return state


@app.get("/_control")
def control_get():
    return state


if __name__ == "__main__":
    uvicorn.run(app, host="127.0.0.1", port=PORT, log_level="warning")
