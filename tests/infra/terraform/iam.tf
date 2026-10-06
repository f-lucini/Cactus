# The machines' own identity, so no user's credentials ever reach them.
#
# - Every instance gets the role cactus-platform-tests-instance: SSM manages it
#   through that role (AmazonSSMManagedInstanceCore), so the account needs no
#   Default Host Management Configuration.
# - With aws_scenarios, the same role is the "host profile" of the AWS
#   end-to-end scenarios: a cactus role, cactus-platform-tests-agent, is deployed
#   from the product's own template (templates/cactus-agent-role.yaml, as `cactus
#   setup -t <instance role ARN>` would) and trusts that instance role only.
#   On the machines, the profile cactus-e2e takes its credentials from the
#   instance metadata (see test-suite.sh). The instance role may assume the
#   cactus role and make the host-side calls cactus makes (the policy below),
#   nothing else: a container cannot reach those credentials (IMDSv2, one hop).

variable "aws_scenarios" {
  description = "Deploy the cactus role the AWS end-to-end scenarios assume, trusted by the instances' role only"
  type        = bool
  default     = false
}
variable "aws_write" {
  description = "With aws_scenarios: also let the instances write the cactus role's inline policy (taking credentials back, the aws_write scenarios)"
  type        = bool
  default     = false
}
variable "agent_role_ceiling" {
  description = "Managed policy attached to the test cactus role: the ceiling of its sessions (the scenarios' EC2 dry runs need EC2 write actions in it)"
  type        = string
  default     = "arn:aws:iam::aws:policy/PowerUserAccess"
}

data "aws_partition" "this" {}
data "aws_caller_identity" "this" {}

resource "aws_iam_role" "instances" {
  name = "cactus-platform-tests-instance"
  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Principal = { Service = "ec2.amazonaws.com" }
      Action    = "sts:AssumeRole"
    }]
  })
}

resource "aws_iam_role_policy_attachment" "ssm" {
  role       = aws_iam_role.instances.name
  policy_arn = "arn:${data.aws_partition.this.partition}:iam::aws:policy/AmazonSSMManagedInstanceCore"
}

# The results go up with the instance's own credentials: a presigned URL is
# signed with the operator's, and dies with them (an SSO session can end long
# before a three-hour run does). Only the run's bucket, only out/.
resource "aws_iam_role_policy" "artifacts" {
  name = "cactus-platform-tests-artifacts"
  role = aws_iam_role.instances.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect   = "Allow"
      Action   = "s3:PutObject"
      Resource = "${aws_s3_bucket.artifacts.arn}/out/*"
    }]
  })
}

resource "aws_iam_instance_profile" "instances" {
  name = "cactus-platform-tests-instance"
  role = aws_iam_role.instances.name
}

locals {
  agent_role_name = "cactus-platform-tests-agent"
  agent_role_arn  = "arn:${data.aws_partition.this.partition}:iam::${data.aws_caller_identity.this.account_id}:role/${local.agent_role_name}"
}

# The cactus role under test: the product's template, with the parameters
# `cactus setup -t` passes. Its trust names the account and checks
# aws:PrincipalArn with ArnLike, so it keeps matching the instance role even if
# that role is recreated (no principal id is pinned).
resource "aws_cloudformation_stack" "agent_role" {
  count         = var.aws_scenarios ? 1 : 0
  name          = "cactus-platform-tests-agent-role"
  template_body = file("${path.module}/../../../templates/cactus-agent-role.yaml")
  capabilities  = ["CAPABILITY_NAMED_IAM"]
  parameters = {
    RoleName            = local.agent_role_name
    TrustedPrincipalArn = aws_iam_role.instances.arn
    RolePolicyArn       = var.agent_role_ceiling
  }
}

# What cactus does from the host during the scenarios, and nothing more.
resource "aws_iam_role_policy" "scenarios" {
  count = var.aws_scenarios ? 1 : 0
  name  = "cactus-e2e-host"
  role  = aws_iam_role.instances.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = concat([
      {
        Sid      = "AssumeTheCactusRole"
        Effect   = "Allow"
        Action   = ["sts:AssumeRole", "sts:SetSourceIdentity", "sts:TagSession"]
        Resource = local.agent_role_arn
      },
      {
        # The escalation guard reads the role's policies and simulates them;
        # revoke reads the role's inline policy.
        Sid      = "ReadTheCactusRole"
        Effect   = "Allow"
        Action   = ["iam:GetRole", "iam:GetRolePolicy", "iam:ListRolePolicies", "iam:ListAttachedRolePolicies", "iam:SimulatePrincipalPolicy"]
        Resource = local.agent_role_arn
      },
      {
        Sid    = "ReadOnlyLookups"
        Effect = "Allow"
        Action = [
          "iam:GetPolicy", "iam:GetPolicyVersion",                                   # session policies by name
          "access-analyzer:ValidatePolicy", "access-analyzer:CheckAccessNotGranted", # request checks
          "cloudtrail:LookupEvents",                                                 # cactus scan (slow)
          "pricing:GetProducts",                                                     # budget estimates
          "bedrock:InvokeModel", "bedrock:InvokeModelWithResponseStream",            # analyses on Bedrock (model)
        ]
        Resource = "*"
      },
      ], var.aws_write ? [{
        Sid      = "TakeCredentialsBack"
        Effect   = "Allow"
        Action   = ["iam:PutRolePolicy", "iam:DeleteRolePolicy"]
        Resource = local.agent_role_arn
    }] : [])
  })
}

output "agent_role_name" {
  value = var.aws_scenarios ? local.agent_role_name : null
}
