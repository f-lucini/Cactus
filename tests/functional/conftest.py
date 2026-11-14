"""
Functional tests on AWS Emulator (https://docs.aws.amazon.com/emulator/),
AWS's own local emulator of its APIs: cactus's code runs end to end
(CloudFormation stacks, IAM roles, STS sessions, revocation, CloudTrail) on
this machine, with no account and nothing sent to AWS.

Each test gets an emulator of its own: a fresh process on a free port of
127.0.0.1, its home (keys, certificate, config) under the test's tmp
directory, telemetry off, stopped at the end, so the developer's ~/.aws and
environment never meet it and the tests never meet AWS.

Where it comes from, in this order:

- `CACTUS_AWS_EMULATOR`: the path of the `aws-emulator` command;
- `aws-emulator` on PATH (Linux: the .deb or .rpm package);
- a Docker image named `aws-emulator` (macOS, Windows: built from the user
  guide's Dockerfile, see docs/development.md).

None: the tests are skipped. The emulator does not evaluate IAM as AWS does
(it is not for testing security): what a policy allows or refuses stays with
the `aws` end-to-end tests.
"""

import json
import os
import shutil
import socket
import subprocess  # nosec B404: the emulator, started with an argument list
import time
from pathlib import Path

import pytest

ACCOUNT = "000000000000"  # the emulator's one account
REGION = "us-east-1"
# The caller the emulator's keys stand for: what a deploying profile's trust names.
CALLER_ARN = f"arn:aws:iam::{ACCOUNT}:user/emulator"
CEILING = "arn:aws:iam::aws:policy/PowerUserAccess"
START_SECONDS = 60
IDLE_TIMEOUT = 900  # a run left behind (a killed pytest) stops by itself
IMAGE = "aws-emulator"


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _command(home: Path) -> tuple[list[str], int]:
    """The command that starts an emulator whose files land under `home`, and its port."""
    options = ["--telemetry", "off", "--idle-timeout", str(IDLE_TIMEOUT)]
    native = os.environ.get("CACTUS_AWS_EMULATOR") or shutil.which("aws-emulator")
    port = _free_port()
    if native:
        return [native, "-p", str(port), *options], port
    docker = shutil.which("docker")
    if docker and subprocess.run([docker, "image", "inspect", IMAGE], capture_output=True).returncode == 0:
        shared = home / ".aws" / "emulator"
        user = ["--user", f"{os.getuid()}:{os.getgid()}"] if hasattr(os, "getuid") else []
        return [docker, "run", "--rm", "--memory=2g", "--memory-swap=2g", *user, "-p", f"127.0.0.1:{port}:{port}",
                "-e", f"HOME={home}", "-e", "EMULATOR_TELEMETRY=off", "-v", f"{shared}:{shared}",
                IMAGE, "-p", str(port), *options], port
    pytest.skip("AWS Emulator not found: install its Linux package, set CACTUS_AWS_EMULATOR, or build the "
                "aws-emulator Docker image (docs/development.md)")


@pytest.fixture
def emulated_aws(monkeypatch, tmp_path):
    """
    A running emulator, and this process's AWS settings pointed at it: host
    profiles `default` and `remote`, both signed with its keys.
    """
    home = tmp_path / "emulator-home"
    (home / ".aws" / "emulator").mkdir(parents=True)
    command, port = _command(home)
    process = subprocess.Popen(command, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,  # nosec B603
                               env={**os.environ, "HOME": str(home), "EMULATOR_TELEMETRY": "off"})
    files = home / ".aws" / "emulator" / str(port)
    try:
        deadline = time.monotonic() + START_SECONDS
        while not _healthy(port, files / "ca.pem"):  # its files are whole once it serves
            if process.poll() is not None or time.monotonic() > deadline:
                pytest.fail(f"AWS Emulator did not start: {' '.join(command)}")
            time.sleep(0.2)
        keys = (files / "emulator_credentials").read_text().split("\n", 1)[1]  # past its [default] header
        aws = tmp_path / "host-aws"
        aws.mkdir()
        (aws / "credentials").write_text(f"[default]\n{keys}\n[remote]\n{keys}\n")
        (aws / "config").write_text(f"[default]\nregion = {REGION}\n[profile remote]\nregion = {REGION}\n")
        for name in list(os.environ):
            if name.startswith("AWS_"):
                monkeypatch.delenv(name)
        monkeypatch.setenv("AWS_ENDPOINT_URL", f"https://127.0.0.1:{port}")
        monkeypatch.setenv("AWS_CA_BUNDLE", str(files / "ca.pem"))
        monkeypatch.setenv("AWS_SHARED_CREDENTIALS_FILE", str(aws / "credentials"))
        monkeypatch.setenv("AWS_CONFIG_FILE", str(aws / "config"))
        monkeypatch.setenv("AWS_EC2_METADATA_DISABLED", "true")
        monkeypatch.setenv("AWS_DISABLE_HOST_PREFIX_INJECTION", "true")
        import boto3

        # boto3's default session keeps the keys it read first: each emulator has its own.
        monkeypatch.setattr(boto3, "DEFAULT_SESSION", None)
        _check_it_is_the_emulator()
        yield aws
    finally:
        process.terminate()
        try:
            process.wait(timeout=20)
        except subprocess.TimeoutExpired:
            process.kill()


def _healthy(port: int, ca: Path) -> bool:
    """Its health route answers `ok`, over its own certificate."""
    import ssl
    import urllib.request

    if not ca.is_file():
        return False
    try:
        context = ssl.create_default_context(cafile=str(ca))
        with urllib.request.urlopen(f"https://127.0.0.1:{port}/__admin/health", context=context,  # nosec B310
                                    timeout=2) as response:
            return response.status == 200
    except (OSError, ssl.SSLError):
        return False


def _check_it_is_the_emulator() -> None:
    """The settings reach the emulator's one account, never a real one, before any test runs."""
    import boto3

    identity = boto3.client("sts", region_name=REGION).get_caller_identity()
    if identity["Account"] != ACCOUNT:
        pytest.fail(f"not the emulator: {json.dumps(identity, default=str)}")


@pytest.fixture
def cactus_role(emulated_aws):
    """
    `cactus setup -p default=PowerUserAccess -t <the caller>`: the cactus role, deployed by its own stack, with
    a ceiling wider than a session's default policy (ReadOnlyAccess), so that a grant has room to widen it.
    """
    import boto3

    from cactus import deploy

    plan, _notes = deploy.plan_from_flags(boto3.Session, permission=f"default={CEILING}", trust=CALLER_ARN)
    deploy.deploy(plan, boto3.Session, sleep=lambda _seconds: time.sleep(0.2))
    return plan
