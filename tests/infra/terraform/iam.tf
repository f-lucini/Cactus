# The machines' own identity, so no user's credentials ever reach them.
#
# - Every instance gets the role cactus-platform-tests-instance: SSM manages it
#   through that role (AmazonSSMManagedInstanceCore), so the account needs no
#   Default Host Management Configuration.
# - With aws_scenarios, the same role is the "host profile" of the AWS
#   end-to-end scenarios, as a user's permission set is: cactus scopes its
#   temporary credentials down with sts:GetScopedCredentials for the session's
#   container, so what this role may do is the sessions' ceiling. Nothing is
#   deployed for cactus itself. On the machines, the profile cactus-e2e takes
#   the role's credentials from the instance metadata (see test-suite.sh); a
#   container cannot reach them (IMDSv2, one hop).

variable "aws_scenarios" {
  description = "Let the instances' role be the AWS end-to-end scenarios' host profile: the ceiling below and the host-side calls cactus makes"
  type        = bool
  default     = false
}
variable "scenarios_ceiling" {
  description = "Managed policy attached to the instances' role with aws_scenarios: the ceiling of the sessions scoped from it (the scenarios' EC2 dry runs need EC2 write actions in it)"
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

# The sessions' ceiling: what the scenarios' containers may ever do, once
# scoped down (their EC2 calls are dry runs).
resource "aws_iam_role_policy_attachment" "scenarios_ceiling" {
  count      = var.aws_scenarios ? 1 : 0
  role       = aws_iam_role.instances.name
  policy_arn = var.scenarios_ceiling
}

# What cactus does from the host during the scenarios, and the two IAM probes
# the escalation guard's scenario needs beyond the ceiling (PowerUserAccess has
# no IAM writes): allowed here, on users that cannot exist, so that only the
# guard layer's explicit deny can refuse them in the container.
resource "aws_iam_role_policy" "scenarios" {
  count = var.aws_scenarios ? 1 : 0
  name  = "cactus-e2e-host"
  role  = aws_iam_role.instances.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Sid    = "ScopeAndLookups"
        Effect = "Allow"
        Action = [
          "sts:GetScopedCredentials",                                                # the sessions' credentials
          "iam:GetPolicy", "iam:GetPolicyVersion", "iam:ListPolicies",               # session policies by name
          "access-analyzer:ValidatePolicy", "access-analyzer:CheckAccessNotGranted", # request checks
          "cloudtrail:LookupEvents",                                                 # cactus scan (slow)
          "pricing:GetProducts",                                                     # budget estimates
          "bedrock:InvokeModel", "bedrock:InvokeModelWithResponseStream",            # analyses on Bedrock (model)
        ]
        Resource = "*"
      },
      {
        Sid      = "GuardProbesOnUsersThatDoNotExist"
        Effect   = "Allow"
        Action   = ["iam:CreateAccessKey", "iam:ListAccessKeys"]
        Resource = "arn:${data.aws_partition.this.partition}:iam::${data.aws_caller_identity.this.account_id}:user/cactus-e2e-nonexistent-*"
      },
    ]
  })
}
