# Tests: what to know before changing or running them

Working notes for whoever touches the tests or the test machines: the traps found so far, and why things are the way they are. Not part of the user guide (`docs/`), which covers the commands: [docs/development.md](../docs/development.md) for the suites, [infra/README.md](infra/README.md) for the machines.

**Topics**

- [The suites](#the-suites)
- [Running them](#running-them)
- [Terraform](#terraform)
- [AWS on the test machines](#aws-on-the-test-machines)
- [Platforms](#platforms)
- [Results](#results)
- [Scaleway](#scaleway)

## The suites

| Suite | Where | Gate | Needs |
|---|---|---|---|
| Unit | `tests/*.py` | none | nothing. AWS is stubbed (`Stubber`), Docker faked (`tests/conftest.py`), the AI review stubbed |
| End-to-end | `tests/e2e/` | `CACTUS_E2E=1` | Docker, the Dev Containers CLI; per marker, more |
| Web UI | `tests/ui/` | `CACTUS_UI_TESTS=1` | Playwright's Chromium, `ui/web/dist` built; Docker for the live session |
| Extension | `ui/vscode-extension/src/test/` | `CACTUS_EXT_TESTS=1` (`npm test`) | a display (Xvfb on Linux); VS Code is downloaded into `.vscode-test/`, or `CACTUS_EXT_EDITOR` names an installed Cursor or Kiro to run the same tests in |
| Desktop checks | `tests/infra/scripts/*-agents.*` | run by `full-run.sh` | a desktop session, the editors installed |

The end-to-end markers:

- `aws`: a host profile with temporary credentials, allowed `sts:GetScopedCredentials`. On the machines, `--aws` is not yet adapted to scoped credentials ([Terraform](#terraform)).
- `slow`: waits for CloudTrail; needs `CACTUS_E2E_SLOW=1`.
- `model`: needs `CACTUS_E2E_MODEL=1`.
- `network`: needs the internet.
- `wsl`, `macos`, `linux`: run on that platform only.

Each gate is decided in `tests/e2e/conftest.py`, `pytest_collection_modifyitems`, with a reason in the skip. A new opt-in goes there too, never as a silent `if` inside a test.

Without AWS, the platform tests are nearly everything:

- about 1400 unit tests;
- 89 of the 137 end-to-end and Web UI tests;
- 21 of the 25 extension tests;
- all the desktop checks.

The AWS scenarios check behaviour that does not change between platforms (STS, IAM, Access Analyzer), except the credential delivery into the container, which the default AWS e2e module covers.

## Running them

- **Never on a developer's machine**, apart from the unit tests, `tsc` and `npm run build`. Endpoint protection on corporate laptops reacts to headless browsers, and the e2e suites build images and start containers.
- **The real `~/.cactus`.** The e2e and extension tests use it, as the product does, and remove the session and workspace records they create. Moving `HOME` would also move `~/.aws`, `~/.docker` (colima's context) and the agents' logins. The Web UI tests are the exception: their server runs with a temporary `HOME` and made-up profiles. The test that needs AWS starts a second server on the real home.
- **One Cactus server per home.** The tests that start `cactus-ui` skip when one is already running, because a second server rotates the token of the first. Run the UI and extension suites one after the other, as `test-suite.sh` does.
- **The first session builds the images**: the tools image, and the agents' image with `agent_cli`. Allow 10-20 minutes the first time on a machine.
- **The Web UI is built from the checkout.** `ui/web/dist` is not committed, so `test-suite.sh` runs `npm ci && npm run build` before the UI suite.
- **Fixed order in the AWS API modules.** The tests of a module share one session and build on each other (approve, then take back, then restart). A failure early in a module makes the later ones fail: read the first failure.

## Terraform

- **Local state**, in `tests/infra/terraform/terraform.tfstate`, git-ignored: it names the account and the resources. Lost state: everything carries the tag `Project=cactus-platform-tests` ([Cleanup](infra/README.md#cleanup)).
- **Pass every flag on every `plan` and `apply`.** An `enable_*` left out defaults to false, and Terraform destroys that machine. `full-run.sh` always passes all of them. By hand, write them in a `terraform.tfvars`, which is git-ignored like the state.
- **Spot instances are one-time.** An interruption terminates the machine. `full-run.sh` notices, and that platform fails. Nothing resumes: run again.
- **Nested virtualization** (WSL 2) exists only on 8th-generation Intel types (c8i, m8i, r8i) and is set with `cpu_options`. On another type, WSL 2 fails to start with no clear error.
- **The WSL machine needs `m8i.xlarge`**: WSL 2's virtual machine, the image builds and three editors do not fit in 8 GiB.
- **The instance profile is new at every apply.** EC2 may refuse it for a few seconds after its creation ("Invalid IAM Instance Profile"). The AWS provider retries; if an apply still fails on it, apply again.
- **`--aws` uses the machines' instance role as the host profile**, its credentials scoped down: no cactus role is deployed. The optional cactus role's e2e module (`tests/e2e/test_cactus_role_e2e.py`) runs only where `CACTUS_E2E_ROLE` names a role deployed from `templates/cactus-agent-role.yaml`; the platform runs do not set it yet. For such a role:
  - **A trust policy change takes about 2 minutes** to apply in IAM. Until then, AssumeRole may be refused.
  - Deploy the product's template; never fork it into Terraform. Its trust names the account root and checks `aws:PrincipalArn` with `ArnLike`, so it keeps matching a principal that is recreated.
  - `sts:SetSourceIdentity` must stay in a statement of its own. `sts:RoleSessionName` is not in the request context when AWS authorises it, so a statement conditioned on that key silently grants nothing (measured on a real account).
- **Mac hosts**:
  - An EC2 Mac host is billed 24 hours at least and cannot be released earlier.
  - After its instance is terminated, the host is scrubbed for up to a couple of hours, during which `destroy` fails on it. Release it later.
  - An account's SSM Quick Setup may update the agent as soon as the instance registers. A reboot during that leaves the Mac without its agent, unreachable (`mac-setup.sh` waits for it).
- **The network.**
  - **Default**: a public subnet with no inbound rule. The cheapest, and safe: nothing listens to the internet, since no rule lets anything in.
  - **`enable_nat`**: no public address on the machines, about 0.05 $/h more.
  - **`existing_subnet_id`**: nothing is created but the security group. The subnet's egress must reach SSM, S3, and every download host of the setup scripts and of the image builds. A proxy that intercepts TLS breaks the downloads that check signatures.

## AWS on the test machines

- **No user credentials go to the machines.** Their only identity is their instance role:
  - it carries SSM's managed policy;
  - it can put objects in the run's bucket under `out/`;
  - with `--aws`, it can make exactly the host-side calls cactus makes, on the test role.
- **IMDSv2 with one hop.** A process on the machine reads the instance role's credentials. A container, one hop further, cannot. The e2e suite checks that the metadata is unreachable from the container.
  - The same limit puts WSL out of reach, since WSL 2 sits behind Windows like a container behind the host. The WSL machine therefore gets the credentials through `credential_process`: `C:\tests\imds-credentials.ps1`, which Windows runs and which reads the metadata.
  - Raising the hop limit to 2 would expose them to containers on Linux.
- **The host profile `cactus-e2e` names no credentials.** botocore and the AWS CLI then look in the instance metadata, which is how the e2e tests find them, with `aws sts get-caller-identity --profile cactus-e2e`. Nothing on the machine is an SSO login, so a test that looked for one would skip.
- **Source identity.** The instance role's session name is the instance id, so cactus declares the instance id as the source identity, and the test role's binding to `aws:userid` accepts it. That is the same path an Identity Center user takes, with a different name.
- **The operator's own credentials** (`CACTUS_TEST_PROFILE`) drive Terraform, SSM and the presigned URLs for the whole run. With SSO, the CLI renews them from the SSO token, which must last the run (`aws sso login` first). A presigned URL dies with the role credentials that signed it, about an hour at worst. That is why results go up with the machine's role, and the URL is only the fallback (Scaleway, WSL).

## Platforms

- **WSL machine**: an Ubuntu imported from its WSL root file system, checked against SHA256SUMS. An imported distribution has no first-run prompt, so nobody has to answer one. Its default user is set in `/etc/wsl.conf`, and systemd needs a `wsl --terminate` to start.
- **Windows jobs run as `tester`** in its autologon session, through a scheduled task (`as-tester.py`). SSM's own context, SYSTEM, has no desktop. A job reports failure with `$global:LASTEXITCODE = 1` as its last statement.
- **Windows PowerShell 5.1 quoting**: arguments with quotes or `&` do not survive the trip to native programs (`wsl.exe`, `npm`). The WSL jobs therefore pass their variables and commands through files in `C:\tests`.
- **Paths without spaces on Windows**: the extension's test runner starts VS Code through an unquoted shell line.
- **macOS**:
  - colima shares only the home directory with containers, so pytest gets `--basetemp` under it.
  - The desktop cannot be captured (screen recording needs a permission nobody can give): check windows with `code --status`.
  - Scripts must run on bash 3.2: no associative arrays, no `${var,,}`, no empty array expanded under `set -u` (`${a[@]+"${a[@]}"}`).
  - Nothing can click a dialog (UI scripting needs an Accessibility permission nobody can give on a test machine), so `mac-agents.sh` gives the editors' answers beforehand, where their "remember" or "don't ask again" keeps them, while the editor is closed: Kiro's trust in the session's SSH host (`workbench.remote.trustedAuthorities` in its global storage) and Open Remote - SSH's unknown host keys (`remote.SSH.verifyUnknownHosts: accept`: its default ssh2 backend ignores the `StrictHostKeyChecking` cactus writes); Cursor 3's "close this window?" at stop (`dialogDontAskAgainPreferences`).
  - `kiro --status` lists a window waiting on Kiro's prompts as `window [1] (demo)` and says "Connection to 'ssh-remote+...' could not be established": the extensions cactus puts in the container are there all the same, so they do not tell that Kiro attached.
- **Kiro and Cursor** are installed from their own packages and not signed in. Some of their behaviour (extension hosts, closing the window) differs when signed in: see [Support status](../docs/agents-and-editors.md#support-status) and [Where help is most useful](../docs/contributing.md#where-help-is-most-useful).
  - Not signed in, they start the session window's extension (which closes the window at stop) late: the Ubuntu checks wait up to a minute for it before stopping, and answer Cursor 3's "close this window?" for as long as the window is there.
  - **Open (November 2026): Kiro 1.5.11 on Ubuntu** keeps its "trust this host" dialog open after `trust_kiro`'s click and a Return, so it never attaches: the three Kiro checks fail with `windows now: demo - Kiro, Kiro`. The dialog's new layout has to be seen (the Ubuntu desktop is Xvfb: `import -window root` while the check waits) before the click can be fixed. A leftover window of another editor once passed for Kiro's: the markers name each editor now.
- **The operator's SSO sign-in must last the whole run** (3-4 hours with WSL): the results' presigned URLs and the final destroy use it. Ending earlier stopped the WSL desktop checks and the destroy in November 2026; the machines were then terminated from the AWS CLI's cached credentials, and the rest destroyed with them exported (`aws configure export-credentials --format env`, `-var profile=`).

## Results

- `full-run.sh` gathers each platform's `results.tgz` into `tests/infra/out/<run>/<platform>/`, and writes `SUMMARY.md` from the JUnit XML. A suite with no XML (a crash before pytest started) shows only in `summary.txt` and in its log.
- **Coverage** measures the host code in the pytest process and in the `python -m cactus` and `cactus-ui` processes the tests start (coverage 7.10's `patch = subprocess`). Code that runs in the containers (`container-bin`) is not measured.
- **Desktop checks** are judged by their `PASS`/`FAIL` lines in `<platform>.log`, not by JUnit.

## Scaleway

- The keys are used only on the operator's machine (`scaleway-mac.sh`), never on a test machine. They are kept as Scaleway's own tools keep them, the same on every platform:
  - the API key in a Scaleway CLI config file of its own, 0600 (`scaleway-mac.sh keys` writes it), or in Scaleway's standard `SCW_*` variables;
  - the SSH key in `~/.ssh/cactus-scaleway`.

  The key's narrow scope and its expiry are what make a plain file acceptable. The script refuses a key path inside any git repository, `.gitignore` names the key files, and `tests/test_no_secrets.py` scans the tree for real-looking keys. A fixture's fake key must look fake to pass: `EXAMPLE`, `TEST` or six zeros in an id, a few characters in a private key's body. The secret never goes on a command line: it is written with `printf`, a builtin, and sent to curl as a header on stdin.
- **Availability is limited**: every macOS type can be out of stock for hours (`no_stock` in the server types), and the order then fails. Poll the server types rather than retrying orders (`create` and `wait-stock` do). Scaleway does not accept prepaid or reloadable cards for the account.
- **No AWS on the Scaleway path**: the working tree goes up and `~/results.tgz` comes down over SSH, so a Scaleway-only run never touches Terraform's state, which an AWS run may be using at the same time. A presigned URL would also die with the operator's credentials, in the middle of a long job.
- **Logins on the Mac are access tokens only.** Claude Code's and Codex's refresh tokens are single-use: a Mac that refreshed a copy of yours would sign you out on your own computer. Codex's copy also says it was just refreshed: Codex refreshes when its last refresh (`last_refresh`) is some days old, whatever the access token's expiry. Claude Code's access token lasts hours, hence the second `logins` before the desktop checks.
- A new Mac may get an old one's address with another host key, which `StrictHostKeyChecking=accept-new` refuses: `create` empties `out/scaleway_known_hosts`.
- A Mac mini cannot be deleted before 24 hours. The script flags it for automatic deletion once it is ready (`schedule_deletion`, refused with 409 while it starts), so nothing needs remembering.
- A policy with no principal gives the key nothing: reads answer with empty lists, an order fails with `403 permissions_denied`.
- A new Mac mini ignores the project's SSH keys and takes only its user's password: `setup` logs in once with it (`SSH_ASKPASS`, from the API) and installs the key. <!-- pragma: allowlist secret (prose, no value) -->
- Scaleway's macOS images have no Homebrew (`mac-install.sh` installs it), and Kiro's command in its app is `bin/code`.
- The setup gives the Mac's user passwordless sudo and autologin. The Mac is disposable, and the editors and the extension host need a desktop session.
- A Unix socket's path is limited to 104 bytes on macOS, and `$TMPDIR` there is long: tests that bind one use the `socket_dir` fixture.
