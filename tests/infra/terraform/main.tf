# Optional test machines for cactus on native Ubuntu, macOS and Windows.
# Never applied without the user asking for it: see ../README.md.
#
# Reached only through SSM (Run Command) over VPC interface endpoints: no SSH,
# no RDP, no inbound rule anywhere. Instances sit in a private subnet and go
# out through a NAT gateway (package installs). SSM uses the account's
# Default Host Management Configuration: no instance profile, no IAM created.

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
  description = "Ubuntu and Windows on Spot (cheaper, may be interrupted); the Mac host cannot be Spot"
  type        = bool
  default     = false
}

variable "region" {
  type    = string
  default = "eu-west-1"
}
variable "az" {
  description = "One AZ where the chosen instance types (mac2.metal, m8i) are offered"
  type        = string
  default     = "eu-west-1a"
}
variable "enable_ubuntu" {
  type    = bool
  default = false
}
variable "enable_windows" {
  type    = bool
  default = false
}
variable "enable_mac" {
  description = "COST WARNING: a macOS instance needs an EC2 Mac dedicated host, billed for at least 24 hours from its allocation (about 17 $ in eu-west-1, September 2026) even if the instance is destroyed earlier. Off by default: turn it on only with the user's agreement on that cost."
  type        = bool
  default     = false
}
variable "mac_host_id" {
  description = "An EC2 Mac dedicated host already allocated (h-...), to put the Mac instance on instead of allocating a new one: its 24 hours are already being billed. Terraform does not manage or release it."
  type        = string
  default     = ""
}
variable "windows_instance_type" {
  type    = string
  default = "m8i.large"
}
variable "mac_instance_type" {
  type    = string
  default = "mac2.metal"
}

# --- network ------------------------------------------------------------------

resource "aws_vpc" "this" {
  cidr_block           = "10.250.0.0/16"
  enable_dns_support   = true
  enable_dns_hostnames = true
  tags                 = { Name = "cactus-platform-tests" }
}

resource "aws_internet_gateway" "this" {
  vpc_id = aws_vpc.this.id
}

resource "aws_subnet" "public" {
  vpc_id            = aws_vpc.this.id
  cidr_block        = "10.250.0.0/24"
  availability_zone = var.az
  tags              = { Name = "cactus-platform-tests-public" }
}

resource "aws_subnet" "private" {
  vpc_id            = aws_vpc.this.id
  cidr_block        = "10.250.1.0/24"
  availability_zone = var.az
  tags              = { Name = "cactus-platform-tests-private" }
}

resource "aws_eip" "nat" {
  domain = "vpc"
}

resource "aws_nat_gateway" "this" {
  allocation_id = aws_eip.nat.id
  subnet_id     = aws_subnet.public.id
  depends_on    = [aws_internet_gateway.this]
}

resource "aws_route_table" "public" {
  vpc_id = aws_vpc.this.id
  route {
    cidr_block = "0.0.0.0/0"
    gateway_id = aws_internet_gateway.this.id
  }
}

resource "aws_route_table_association" "public" {
  subnet_id      = aws_subnet.public.id
  route_table_id = aws_route_table.public.id
}

resource "aws_route_table" "private" {
  vpc_id = aws_vpc.this.id
  route {
    cidr_block     = "0.0.0.0/0"
    nat_gateway_id = aws_nat_gateway.this.id
  }
}

resource "aws_route_table_association" "private" {
  subnet_id      = aws_subnet.private.id
  route_table_id = aws_route_table.private.id
}

# The default security group of the VPC: no rules at all.
resource "aws_default_security_group" "this" {
  vpc_id = aws_vpc.this.id
}

# Instances: nothing in; out only HTTPS/HTTP (packages, the endpoints).
resource "aws_security_group" "instances" {
  name        = "cactus-platform-tests-instances"
  description = "Test instances: no ingress"
  vpc_id      = aws_vpc.this.id
  egress {
    description = "HTTPS"
    from_port   = 443
    to_port     = 443
    protocol    = "tcp"
    cidr_blocks = ["0.0.0.0/0"]
  }
  egress {
    description = "HTTP (package mirrors)"
    from_port   = 80
    to_port     = 80
    protocol    = "tcp"
    cidr_blocks = ["0.0.0.0/0"]
  }
}

# Endpoints: HTTPS in, only from the instances' group.
resource "aws_security_group" "endpoints" {
  name        = "cactus-platform-tests-endpoints"
  description = "SSM interface endpoints: HTTPS from the test instances only"
  vpc_id      = aws_vpc.this.id
  ingress {
    description     = "HTTPS from the test instances"
    from_port       = 443
    to_port         = 443
    protocol        = "tcp"
    security_groups = [aws_security_group.instances.id]
  }
}

resource "aws_vpc_endpoint" "interface" {
  for_each            = toset(["ssm", "ssmmessages", "ec2messages"])
  vpc_id              = aws_vpc.this.id
  service_name        = "com.amazonaws.${var.region}.${each.key}"
  vpc_endpoint_type   = "Interface"
  subnet_ids          = [aws_subnet.private.id]
  security_group_ids  = [aws_security_group.endpoints.id]
  private_dns_enabled = true
  tags                = { Name = "cactus-platform-tests-${each.key}" }
}

resource "aws_vpc_endpoint" "s3" {
  vpc_id            = aws_vpc.this.id
  service_name      = "com.amazonaws.${var.region}.s3"
  vpc_endpoint_type = "Gateway"
  route_table_ids   = [aws_route_table.private.id]
  tags              = { Name = "cactus-platform-tests-s3" }
}

# --- artifacts bucket (code tarball in, long command outputs out) --------------

resource "random_id" "bucket" {
  byte_length = 4
}

resource "aws_s3_bucket" "artifacts" {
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
  common = {
    subnet_id              = aws_subnet.private.id
    vpc_security_group_ids = [aws_security_group.instances.id]
  }
}

resource "aws_instance" "ubuntu" {
  count         = var.enable_ubuntu ? 1 : 0
  ami           = data.aws_ssm_parameter.ubuntu.value
  instance_type = "m8i.large"
  subnet_id     = local.common.subnet_id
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
  vpc_security_group_ids = local.common.vpc_security_group_ids
  metadata_options {
    http_tokens = "required"
  }
  root_block_device {
    volume_size = 60
    volume_type = "gp3"
    encrypted   = true
  }
  tags       = { Name = "cactus-test-ubuntu" }
  depends_on = [aws_vpc_endpoint.interface, aws_nat_gateway.this]
}

resource "aws_instance" "windows" {
  count         = var.enable_windows ? 1 : 0
  ami           = data.aws_ssm_parameter.windows.value
  instance_type = var.windows_instance_type
  subnet_id     = local.common.subnet_id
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
  vpc_security_group_ids = local.common.vpc_security_group_ids
  # WSL2 (under the container engine) needs a hypervisor: nested virtualization.
  cpu_options {
    nested_virtualization = "enabled"
  }
  metadata_options {
    http_tokens = "required"
  }
  root_block_device {
    volume_size = 100
    volume_type = "gp3"
    encrypted   = true
  }
  tags       = { Name = "cactus-test-windows" }
  depends_on = [aws_vpc_endpoint.interface, aws_nat_gateway.this]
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
  availability_zone = var.az
  tags              = { Name = "cactus-test-mac" }
}

resource "aws_instance" "mac" {
  count                  = var.enable_mac ? 1 : 0
  ami                    = data.aws_ami.macos.id
  instance_type          = var.mac_instance_type
  host_id                = var.mac_host_id != "" ? var.mac_host_id : aws_ec2_host.mac[0].id
  subnet_id              = local.common.subnet_id
  vpc_security_group_ids = local.common.vpc_security_group_ids
  metadata_options {
    http_tokens = "required"
  }
  root_block_device {
    volume_size = 200
    volume_type = "gp3"
    encrypted   = true
  }
  tags       = { Name = "cactus-test-mac" }
  depends_on = [aws_vpc_endpoint.interface, aws_nat_gateway.this]
}

output "bucket" {
  value = aws_s3_bucket.artifacts.id
}
output "ubuntu_id" {
  value = one(aws_instance.ubuntu[*].id)
}
output "windows_id" {
  value = one(aws_instance.windows[*].id)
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
