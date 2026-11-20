"""
Cactus against AWS Emulator (see conftest.py).

Sessions scope the profile's own temporary credentials down with
sts:GetScopedCredentials (credentials.py). The emulator's caller is an IAM
user with long-term keys, which GetScopedCredentials refuses (a session token
of theirs would be needed first), and whether the emulator implements the API
at all (announced in November 2026) has not been checked. Until both are, the
session scenarios that ran here on the cactus role are covered by the unit
tests (stubbed STS) and the `aws` end-to-end tests (real STS) only.
"""

import pytest

pytestmark = pytest.mark.skip(reason="sessions need sts:GetScopedCredentials, not yet run on AWS Emulator")


def test_sessions_on_the_emulator_are_pending():
    """A placeholder, so the suite says why it runs nothing rather than nothing at all."""
