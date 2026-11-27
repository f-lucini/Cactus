# Optional test machines for cactus on native Ubuntu, Windows (cactus in WSL)
# and macOS. Never applied without the user asking for it: see ../README.md and
# ../../README.md (what to know before changing this).
#
# Reached only through SSM Run Command: no SSH, no RDP, no inbound rule
# anywhere. Network, one of three (network.tf):
#   - default: a new VPC with a public subnet; each instance has a public IPv4
#     address that only serves outbound traffic (no NAT, no endpoints: they
#     were most of the fixed hourly cost);
#   - enable_nat: the instances in a private subnet behind a NAT gateway;
#   - existing_subnet_id: the instances in a subnet of yours, whose way out
#     (route, NAT, proxy, endpoints) is yours too.
# Every instance gets a role of its own (iam.tf): SSM through it, and, with
# aws_scenarios, the AWS end-to-end scenarios with that role as the host
# profile, its credentials scoped down (sts:GetScopedCredentials). No user's
# credentials ever reach the machines. Ubuntu and Windows on Spot.

provider "aws" {
  region  = var.region
  profile = var.profile
  default_tags {
    tags = { Project = "cactus-platform-tests" }
  }
}

variable "profile" {
  description = "AWS profile to create the test machines with: the user names it, there is no default"
  type        = string
}
variable "use_spot" {
  description = "Ubuntu and Windows on Spot (much cheaper, may be interrupted: the run then starts over); the Mac host cannot be Spot"
  type        = bool
  default     = true
}

variable "region" {
  type    = string
  default = "eu-west-1"
}
variable "az" {
  description = "One AZ where the chosen instance types (mac2.metal, m8i) are offered; with existing_subnet_id, the subnet's AZ is used instead"
  type        = string
  default     = "eu-west-1a"
}
variable "enable_ubuntu" {
  type    = bool
  default = false
}
variable "enable_wsl" {
  description = "Windows with cactus inside a WSL 2 Ubuntu (Docker Engine in WSL, the editor on Windows)"
  type        = bool
  default     = false
}
variable "enable_mac" {
  description = "COST WARNING: a macOS instance needs an EC2 Mac dedicated host, billed for at least 24 hours from its allocation (about 17 $ in eu-west-1, September 2026) even if the instance is destroyed earlier. Off by default: turn it on only with the user's agreement on that cost (Scaleway is cheaper: ../README.md)."
  type        = bool
  default     = false
}
variable "mac_host_id" {
  description = "An EC2 Mac dedicated host already allocated (h-...), to put the Mac instance on instead of allocating a new one: its 24 hours are already being billed. Terraform does not manage or release it."
  type        = string
  default     = ""
}
variable "ubuntu_instance_type" {
  type    = string
  default = "m8i.large"
}
variable "windows_instance_type" {
  description = "The WSL machine (Windows): nested virtualization (WSL 2) is offered only on 8th-generation Intel types (c8i, m8i, r8i). xlarge: WSL 2's virtual machine, the container builds and the editors need its 16 GiB"
  type        = string
  default     = "m8i.xlarge"
}
variable "mac_instance_type" {
  type    = string
  default = "mac2.metal"
}

# --- artifacts bucket (code tarball in, results and logs out) -------------------

resource "random_id" "bucket" {
  byte_length = 4
}

resource "aws_s3_bucket" "artifacts" {
  # One run's code and results, a week at most, destroyed with the run: nothing to replicate, version or log.
  # checkov:skip=CKV_AWS_144: a single run's artifacts, destroyed at its end
  # checkov:skip=CKV_AWS_21: objects expire in 7 days and the bucket is destroyed with the run
  # checkov:skip=CKV_AWS_18: short-lived test bucket reached only by the run's presigned URLs and the instances' role
  # checkov:skip=CKV2_AWS_62: nothing reacts to the run's uploads
  # checkov:skip=CKV_AWS_145: SSE-S3 (the default) is enough for test artifacts; a KMS key would outlive the run
  bucket        = "cactus-platform-tests-${random_id.bucket.hex}"
  force_destroy = true
}

resource "aws_s3_bucket_public_access_block" "artifacts" {
  bucket                  = aws_s3_bucket.artifacts.id
  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}

resource "aws_s3_bucket_lifecycle_configuration" "artifacts" {
  bucket = aws_s3_bucket.artifacts.id
  rule {
    id     = "expire"
    status = "Enabled"
    filter {}
    expiration {
      days = 7
    }
    abort_incomplete_multipart_upload {
      days_after_initiation = 1
    }
  }
}

# --- instances ------------------------------------------------------------------

data "aws_ssm_parameter" "ubuntu" {
  name = "/aws/service/canonical/ubuntu/server/24.04/stable/current/amd64/hvm/ebs-gp3/ami-id"
}

data "aws_ssm_parameter" "windows" {
  name = "/aws/service/ami-windows-latest/Windows_Server-2025-English-Full-Base"
}

data "aws_ami" "macos" {
  most_recent = true
  owners      = ["amazon"]
  filter {
    name   = "name"
    values = ["amzn-ec2-macos-26.*-arm64"]
  }
}

locals {
  # The Windows machines, by platform: the WSL one only (native Windows is not supported).
  windows = var.enable_wsl ? { wsl = "cactus-test-wsl" } : {}
  # IMDSv2 only, one hop: a process on the machine reads the instance role's
  # credentials, a container on it (one hop further) cannot.
  metadata = { http_tokens = "required", http_put_response_hop_limit = 1 }
}

resource "aws_instance" "ubuntu" {
  count                = var.enable_ubuntu ? 1 : 0
  ami                  = data.aws_ssm_parameter.ubuntu.value
  instance_type        = var.ubuntu_instance_type
  subnet_id            = local.instance_subnet
  iam_instance_profile = aws_iam_instance_profile.instances.name
  # null: the subnet decides (public by default, none behind the NAT).
  associate_public_ip_address = local.public_ip
  dynamic "instance_market_options" {
    for_each = var.use_spot ? [1] : []
    content {
      market_type = "spot"
      spot_options {
        spot_instance_type             = "one-time"
        instance_interruption_behavior = "terminate"
      }
    }
  }
  vpc_security_group_ids = [aws_security_group.instances.id]
  metadata_options {
    http_tokens                 = local.metadata.http_tokens
    http_put_response_hop_limit = local.metadata.http_put_response_hop_limit
  }
  root_block_device {
    volume_size = 60
    volume_type = "gp3"
    encrypted   = true
  }
  tags       = { Name = "cactus-test-ubuntu" }
  depends_on = [terraform_data.network_ready]
}

resource "aws_instance" "windows" {
  # checkov:skip=CKV_AWS_126: a test machine of a few hours: detailed monitoring is a cost with no reader
  for_each             = local.windows
  ami                  = data.aws_ssm_parameter.windows.value
  instance_type        = var.windows_instance_type
  ebs_optimized        = true
  subnet_id            = local.instance_subnet
  iam_instance_profile = aws_iam_instance_profile.instances.name
  # null: the subnet decides (public by default, none behind the NAT).
  associate_public_ip_address = local.public_ip
  dynamic "instance_market_options" {
    for_each = var.use_spot ? [1] : []
    content {
      market_type = "spot"
      spot_options {
        spot_instance_type             = "one-time"
        instance_interruption_behavior = "terminate"
      }
    }
  }
  vpc_security_group_ids = [aws_security_group.instances.id]
  # WSL 2 needs a hypervisor: nested virtualization.
  cpu_options {
    nested_virtualization = "enabled"
  }
  metadata_options {
    http_tokens                 = local.metadata.http_tokens
    http_put_response_hop_limit = local.metadata.http_put_response_hop_limit
  }
  # WSL's virtual disk grows and never shrinks, and holds Docker's images for every editor and the
  # suites' builds: 100 GiB filled up during the desktop checks (November 2026), SSM included.
  root_block_device {
    volume_size = 200
    volume_type = "gp3"
    encrypted   = true
  }
  tags       = { Name = each.value }
  depends_on = [terraform_data.network_ready]
}

# Warns at every plan and apply with enable_mac on: the cost of a Mac host is not
# obvious from the instance type, and it cannot be cut short.
check "mac_cost" {
  assert {
    condition     = !var.enable_mac
    error_message = "enable_mac=true: ${var.mac_host_id == "" ? "a new EC2 Mac dedicated host is allocated and billed for at least 24 hours (about 17 $ in eu-west-1, September 2026: check the Price List API), even if destroyed earlier" : "the Mac instance goes on the existing host ${var.mac_host_id}, billed until someone releases it (not before 24 hours from its allocation)"}. Release the host when done: see ../README.md, Cleanup."
  }
}

resource "aws_ec2_host" "mac" {
  count             = var.enable_mac && var.mac_host_id == "" ? 1 : 0
  instance_type     = var.mac_instance_type
  availability_zone = local.az
  tags              = { Name = "cactus-test-mac" }
}

resource "aws_instance" "mac" {
  count                       = var.enable_mac ? 1 : 0
  ami                         = data.aws_ami.macos.id
  instance_type               = var.mac_instance_type
  host_id                     = var.mac_host_id != "" ? var.mac_host_id : aws_ec2_host.mac[0].id
  subnet_id                   = local.instance_subnet
  iam_instance_profile        = aws_iam_instance_profile.instances.name
  associate_public_ip_address = local.public_ip
  vpc_security_group_ids      = [aws_security_group.instances.id]
  metadata_options {
    http_tokens                 = local.metadata.http_tokens
    http_put_response_hop_limit = local.metadata.http_put_response_hop_limit
  }
  root_block_device {
    volume_size = 200
    volume_type = "gp3"
    encrypted   = true
  }
  tags       = { Name = "cactus-test-mac" }
  depends_on = [terraform_data.network_ready]
}

output "bucket" {
  value = aws_s3_bucket.artifacts.id
}
output "ubuntu_id" {
  value = one(aws_instance.ubuntu[*].id)
}
output "wsl_id" {
  value = try(aws_instance.windows["wsl"].id, null)
}
output "mac_id" {
  value = one(aws_instance.mac[*].id)
}
output "mac_host_id" {
  value = var.enable_mac ? (var.mac_host_id != "" ? var.mac_host_id : one(aws_ec2_host.mac[*].id)) : null
}
output "region" {
  value = var.region
}
