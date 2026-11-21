"""
Signing in to AWS again from the Web UI, for a session whose SSO login ends.

The session warns half an hour before (a `login` notification with the action
`signin`); this runs `aws sso login --no-browser` on the host for the profile
that carries the SSO settings and returns the address the CLI prints, which
the page opens. Once the user approves, the CLI writes the host's SSO cache,
and every running session renews its credentials within half a minute
(ssologin.LoginWatch): the container gets them through its credential files,
as with any renewal. Only the host's own profiles are accepted, by name.
"""

import botocore.session
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from cactus.config import PROFILE_PATTERN
from cactus.ssologin import start_sso_login

router = APIRouter(prefix="/aws", tags=["aws"])


class SigninRequest(BaseModel):
    profile: str = Field(max_length=64, description="A host profile whose SSO login to renew")


class SigninResponse(BaseModel):
    profile: str = Field(description="The profile that carries the SSO settings, which the CLI signs in")
    url: str = Field(description="Where to approve the sign-in")
    code: str = Field("", description="The code the page asks to confirm")


@router.post("/signin", response_model=SigninResponse, summary="Start `aws sso login` for a profile, on the host")
def signin(request: SigninRequest) -> SigninResponse:
    if not PROFILE_PATTERN.match(request.profile):
        raise HTTPException(status_code=400, detail="not a profile name")
    full_config = botocore.session.get_session().full_config
    if request.profile not in full_config.get("profiles", {}):
        raise HTTPException(status_code=404, detail=f"no profile {request.profile!r} on this computer")
    try:
        found = start_sso_login(request.profile, full_config)
    except (ValueError, OSError) as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    if not found["url"].startswith("https://"):
        raise HTTPException(status_code=502, detail="the AWS CLI printed an address that is not https")
    return SigninResponse(profile=found["profile"], url=found["url"], code=found.get("code", ""))
