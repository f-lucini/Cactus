# AWS access

How a session gets AWS credentials, how they are limited, and how more access is asked for and taken back. How to set it up: [Setting up AWS](../aws-setup.md), [Session policies](../session-policies.md), [Permission requests](../permission-requests.md).

## Three layers decide what a session can do

```
the role's policy (the ceiling, deployed once)      ∩   what AWS allows at all (SCPs, resource policies)
  └─ the session policy (chosen per session and profile)
       └─ grants you approved (added to the session policy, never beyond the ceiling)
```

- **The role** is deployed once per account. Its managed policy is both attached and set as its permissions boundary: that is the most any session in the account can ever do, and it changes only when the role is deployed again.
- **The session policy** is passed when the role is assumed. AWS grants the intersection of the role's permissions and the session policy, so a session is at most what both allow. Sessions start read-only unless you choose otherwise.
- **Grants** are statements you approved. They are added to the session's inline policy and applied by assuming the role again: the next credentials carry them.

The choices behind it:

- **The ceiling is also the boundary.** Because the role's policy is its boundary, the IAM permissions your own permission set uses to revoke sessions (writing an inline deny on the role) can only take access away, never add it.
- **No hopping.** The role always denies assuming roles. A session cannot leave its session policy behind by assuming another role, its own included.
- **The role denies only that.** Every other deny belongs to the session, so a session that legitimately needs, say, `iam:PassRole` can be given it, and another is not.
- **Fail closed.** A profile without a policy Cactus can resolve gets no credentials, and the table you confirm at start shows, per profile, the account, the role and the policies before anything is assumed.
- **Checks use your credentials.** Policy lookups and the escalation check run on your machine with your own profile, never with the session's credentials.

## Temporary credentials, renewed on the host

Each profile's credentials last at most an hour. The host renews them well before they expire and replaces the files the container reads; the container never sees your SSO login or the profile that assumed the role. At stop the files are deleted. When your own SSO login is about to expire, the host says so ahead of time, and a new `aws sso login` lets renewal carry on.

Every session also records who ran it: the caller's user name as the STS source identity, which the session cannot change and which CloudTrail stamps on every event. By default the role's trust policy accepts only the caller's own name, so nobody can start a session in a colleague's name. The report reads the user from what AWS recorded, not from any name the session chose.

## The escalation guard

A session whose permissions reach IAM could rewrite its own limits: create a role and pass it to a service, attach a policy, add a user. The escalation guard adds graded denies against those actions to the session policy (`low`, `medium`, `high`). At start Cactus asks IAM what each profile's effective permissions allow, and raises the guard to `medium` for a profile that can escalate, telling you so; you can turn it back off for that session. The denies are part of the session policy, so they cost part of its size budget, which the guard's levels are sized to fit.

## Permission requests

```
agent ── cactus-perm request ──▶ requests directory ──▶ host: checks, shows you the request
                                                           you: approve (session or workspace), edit, deny
agent ◀── cactus-perm wait ───── answers directory (read-only for the container) ◀──┘
```

- **Files, not an endpoint.** A request is a file the agent writes; the answer is a file the host writes where the container can only read. Nothing listens, and it is the same on every platform.
- **Everything from the container is untrusted.** Requests are size-limited, checked field by field, stripped of control characters before they are shown, and never followed through a symbolic link. The reason and the statements were written by the agent and are shown to you as data.
- **Checks are advice.** Before you answer, IAM Access Analyzer validates the statements and, when you enabled it, a model reviews the request against the chat. Both warn; neither approves or denies. You can always approve, edit or deny whatever they say.
- **A grant cannot exceed the ceiling.** It is an `Allow` in the session policy: it cannot go beyond the role or lift a deny. A grant saved for the workspace is applied again at the next session on that workspace, and shown at start.
- **The agent plans with what it got.** The answer says what was granted, which may be less than, or different from, what was asked.

## Taking access back

A grant you remove, or a whole session you revoke, is taken out of the next credentials. But credentials already issued would stay valid until they expire, and the container may have kept a copy. So Cactus also adds a deny to the role for that session's credentials issued before now, using the time AWS stamps on them: the old copies stop working at once, in AWS itself. The deny names only this session and expires with its credentials; later sessions clean the expired entries up.

Revoking a session keeps the container and the editor running with no AWS access, so you can look at what it did.
