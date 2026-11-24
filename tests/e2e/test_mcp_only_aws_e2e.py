"""
End-to-end: `mcp_only` is enforced by IAM, not by the agent's instructions.

The session's layers are made as a session makes them (Cactus's `readonly`, the
always-on role deny, MCP_ONLY_DENY) and scoped from the host profile's own
credentials. Then, with those credentials:

- a direct call, as the AWS CLI or an SDK in the container makes it, is
  refused with an explicit deny;
- the same call through the AWS MCP Server, signed with the same credentials
  as the proxy in the container signs it, succeeds: the server marks what it
  forwards with aws:ViaAWSMCPService;
- through the server, the session policy still applies: a write `readonly`
  does not allow is refused, by the user's own identity.

AWS calls: sts:GetCallerIdentity, sts:GetScopedCredentials (two layers),
s3:ListBuckets, ec2:DescribeRegions, lambda:ListFunctions (direct, denied);
through the server s3:ListBuckets and s3:CreateBucket (denied: nothing is
created). Internet: the AWS MCP Server's endpoint.

    CACTUS_E2E=1 pytest tests/e2e/test_mcp_only_aws_e2e.py -v
"""

import json
import os
import secrets
import urllib.error
import urllib.request
from typing import Any, Optional

import pytest

from cactus.agents import AWS_MCP_REGIONS
from cactus.config import PolicySpec
from cactus.credentials import profile_credentials, scoped_credentials, scoped_duration
from cactus.escalation import ASSUME_ROLE_DENY
from cactus.policies import MCP_ONLY_DENY, resolve_policy

from .conftest import PROFILE

pytestmark = [pytest.mark.e2e, pytest.mark.aws, pytest.mark.network]


@pytest.fixture(scope="module")
def scoped():
    """The agent's credentials under mcp_only, and their region."""
    if os.environ.get("CACTUS_E2E") != "1":
        pytest.skip("set CACTUS_E2E=1 to run the end-to-end tests")
    import boto3
    from botocore.exceptions import BotoCoreError, ClientError

    from cactus.ssologin import profile_session
    host = profile_session(PROFILE)
    region = host.region_name or "us-east-1"
    sts = host.client("sts", region_name=region)
    try:
        account = sts.get_caller_identity()["Account"]
    except (BotoCoreError, ClientError) as e:
        pytest.skip(f"profile {PROFILE} has no valid session (run `aws sso login`): {e}")
    policy = resolve_policy(PolicySpec(managed=["readonly"]), account, None, [], [ASSUME_ROLE_DENY, MCP_ONLY_DENY])

    def layer_client(c):
        return boto3.Session(aws_access_key_id=c.access_key_id, aws_secret_access_key=c.secret_access_key,
                             aws_session_token=c.session_token, region_name=region).client("sts")
    credentials = scoped_credentials(sts, policy.layers(), scoped_duration(profile_credentials(host), 900),
                                     "cactus e2e: mcp_only", layer_client)
    return credentials, region


def test_direct_calls_are_denied_by_iam(scoped):
    import boto3
    from botocore.exceptions import ClientError
    credentials, region = scoped
    agent = boto3.Session(aws_access_key_id=credentials.access_key_id,
                          aws_secret_access_key=credentials.secret_access_key,
                          aws_session_token=credentials.session_token, region_name=region)
    for call in (lambda: agent.client("s3").list_buckets(), lambda: agent.client("ec2").describe_regions(),
                 lambda: agent.client("lambda").list_functions()):
        with pytest.raises(ClientError) as refused:
            call()
        assert "explicit deny" in refused.value.response["Error"].get("Message", "")


class _McpClient:
    """Streamable HTTP JSON-RPC to the AWS MCP Server, SigV4-signed as the proxy signs it."""

    def __init__(self, credentials: Any, region: str):
        from botocore.credentials import Credentials
        self.region = region if region in AWS_MCP_REGIONS else "us-east-1"
        self.url = f"https://aws-mcp.{self.region}.api.aws/mcp"
        self.credentials = Credentials(credentials.access_key_id, credentials.secret_access_key,
                                       credentials.session_token)
        self.session_id: Optional[str] = None
        self.next_id = 0

    def call(self, method: str, params: Optional[dict] = None, notify: bool = False) -> Optional[dict]:
        from botocore.auth import SigV4Auth
        from botocore.awsrequest import AWSRequest
        self.next_id += 1
        body: dict[str, Any] = {"jsonrpc": "2.0", "method": method, **({"params": params} if params else {})}
        if not notify:
            body["id"] = self.next_id
        data = json.dumps(body).encode()
        headers = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream",
                   **({"Mcp-Session-Id": self.session_id} if self.session_id else {})}
        signed = AWSRequest(method="POST", url=self.url, data=data, headers=headers)
        SigV4Auth(self.credentials, "aws-mcp", self.region).add_auth(signed)
        request = urllib.request.Request(self.url, data=data, headers=dict(signed.headers.items()), method="POST")
        with urllib.request.urlopen(request, timeout=90) as response:  # nosec B310 (AWS's https endpoint)
            self.session_id = response.headers.get("Mcp-Session-Id") or self.session_id
            text = response.read().decode()
        if notify or not text.strip():
            return None
        if text.lstrip().startswith("{"):
            return json.loads(text)
        return next(json.loads(line[5:]) for line in text.splitlines() if line.startswith("data:"))

    def run(self, code: str) -> dict:
        """The server's run_script tool: Python with call_boto3, on the caller's own credentials."""
        outcome = self.call("tools/call", {"name": "aws___run_script", "arguments": {"code": code}})
        return json.loads(outcome["result"]["content"][0]["text"])


def test_calls_through_the_aws_mcp_server_pass_within_the_session_policy(scoped):
    credentials, region = scoped
    client = _McpClient(credentials, region)
    try:
        client.call("initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                                   "clientInfo": {"name": "cactus-e2e", "version": "0"}})
    except urllib.error.URLError as e:
        pytest.skip(f"the AWS MCP Server is not reachable: {e}")
    client.call("notifications/initialized", notify=True)
    tools = [t["name"] for t in client.call("tools/list", {})["result"]["tools"]]
    assert "aws___run_script" in tools

    listed = client.run('r = await call_boto3(service_name="s3", operation_name="ListBuckets")\n'
                        'result = {"n": len(r.get("Buckets", []))}\nresult')
    assert listed["status"] == "success", listed

    bucket = f"cactus-e2e-mcp-denied-{secrets.token_hex(4)}"
    created = client.run(f'r = await call_boto3(service_name="s3", operation_name="CreateBucket", '
                         f'region_name="{region}", params={{"Bucket": "{bucket}", "CreateBucketConfiguration": '
                         f'{{"LocationConstraint": "{region}"}}}})\nresult = r\nresult')
    assert created["status"] == "error" and "AccessDenied" in created["error"], created
