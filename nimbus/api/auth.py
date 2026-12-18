import os
from secrets import compare_digest
from typing import Annotated

from fastapi import Depends, HTTPException, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

bearer = HTTPBearer(auto_error=False)


def load_tokens() -> dict[str, str]:
    tokens = {}
    for user_id in ("alice", "anton", "olga", "boris"):
        token = os.environ[f"NIMBUS_TOKEN_{user_id.upper()}"]
        if not token or not token.isascii() or any(c.isspace() for c in token):
            raise RuntimeError(f"Invalid token configuration for {user_id}")
        if token in tokens.values():
            raise RuntimeError("Each NimbusDesk user must have a distinct token")
        tokens[user_id] = token
    return tokens


def unauthorized() -> HTTPException:
    return HTTPException(
        status_code=401,
        detail="Invalid or missing credentials",
        headers={"WWW-Authenticate": "Bearer"},
    )


async def current_user_id(
    request: Request,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)],
) -> str:
    if credentials and credentials.credentials.isascii():
        for user_id, token in request.app.state.tokens.items():
            if compare_digest(credentials.credentials, token):
                return user_id
    raise unauthorized()
