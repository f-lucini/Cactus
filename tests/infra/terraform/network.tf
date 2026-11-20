# Where the instances run. Three layouts, chosen with two variables:
#
#   (default)            a new VPC, one public subnet, a public IPv4 address per
#                        instance: the cheapest (no NAT gateway, no endpoints).
#                        With no inbound rule, the address only serves the
#                        instance's own outbound connections.
#   enable_nat = true    a new VPC, the instances in a private subnet with no
#                        public address, out through a NAT gateway (about
#                        0.05 $/h more, plus its traffic).
#   existing_subnet_id   a subnet of yours (its VPC is looked up). Terraform adds
#                        only the instances' security group. The way out (a NAT,
#                        a proxy, the SSM, EC2 messages and S3 endpoints) must
#                        already be there: the machines need SSM, S3, and the
#                        package mirrors and downloads of the setup scripts.

variable "enable_nat" {
  description = "New VPC with the instances in a private subnet behind a NAT gateway (no public address on them). Off by default: a public subnet with no inbound rule is cheaper"
  type        = bool
  default     = false
}
variable "existing_subnet_id" {
  description = "Run the instances in this existing subnet instead of creating a VPC (its VPC, routing and egress are yours; see network.tf)"
  type        = string
  default     = ""
}
variable "existing_subnet_public_ip" {
  description = "With existing_subnet_id: give the instances a public IPv4 address (true), none (false), or follow the subnet's setting (null)"
  type        = bool
  default     = null
}

locals {
  create_vpc = var.existing_subnet_id == ""
  az         = local.create_vpc ? var.az : data.aws_subnet.existing[0].availability_zone
  vpc_id     = local.create_vpc ? aws_vpc.this[0].id : data.aws_subnet.existing[0].vpc_id
  instance_subnet = (local.create_vpc
    ? (var.enable_nat ? aws_subnet.private[0].id : aws_subnet.public[0].id)
  : var.existing_subnet_id)
  public_ip = local.create_vpc ? null : var.existing_subnet_public_ip
}

check "network_choice" {
  assert {
    condition     = !(var.enable_nat && var.existing_subnet_id != "")
    error_message = "enable_nat applies to the VPC Terraform creates; with existing_subnet_id the subnet's own egress is used and enable_nat is ignored."
  }
}

data "aws_subnet" "existing" {
  count = local.create_vpc ? 0 : 1
  id    = var.existing_subnet_id
}

resource "aws_vpc" "this" {
  # checkov:skip=CKV2_AWS_11: the test run's own VPC, no ingress, destroyed at the end; flow logs would outlive it
  count                = local.create_vpc ? 1 : 0
  cidr_block           = "10.250.0.0/16"
  enable_dns_support   = true
  enable_dns_hostnames = true
  tags                 = { Name = "cactus-platform-tests" }
}

resource "aws_internet_gateway" "this" {
  count  = local.create_vpc ? 1 : 0
  vpc_id = aws_vpc.this[0].id
}

# The instances' subnet by default; with enable_nat, only the NAT gateway's.
resource "aws_subnet" "public" {
  count                   = local.create_vpc ? 1 : 0
  vpc_id                  = aws_vpc.this[0].id
  cidr_block              = "10.250.0.0/24"
  availability_zone       = var.az
  map_public_ip_on_launch = !var.enable_nat
  tags                    = { Name = "cactus-platform-tests-public" }
}

resource "aws_route_table" "public" {
  count  = local.create_vpc ? 1 : 0
  vpc_id = aws_vpc.this[0].id
  route {
    cidr_block = "0.0.0.0/0"
    gateway_id = aws_internet_gateway.this[0].id
  }
}

resource "aws_route_table_association" "public" {
  count          = local.create_vpc ? 1 : 0
  subnet_id      = aws_subnet.public[0].id
  route_table_id = aws_route_table.public[0].id
}

resource "aws_subnet" "private" {
  count             = local.create_vpc && var.enable_nat ? 1 : 0
  vpc_id            = aws_vpc.this[0].id
  cidr_block        = "10.250.1.0/24"
  availability_zone = var.az
  tags              = { Name = "cactus-platform-tests-private" }
}

resource "aws_eip" "nat" {
  count  = local.create_vpc && var.enable_nat ? 1 : 0
  domain = "vpc"
}

resource "aws_nat_gateway" "this" {
  count         = local.create_vpc && var.enable_nat ? 1 : 0
  allocation_id = aws_eip.nat[0].id
  subnet_id     = aws_subnet.public[0].id
  depends_on    = [aws_internet_gateway.this]
}

resource "aws_route_table" "private" {
  count  = local.create_vpc && var.enable_nat ? 1 : 0
  vpc_id = aws_vpc.this[0].id
  route {
    cidr_block     = "0.0.0.0/0"
    nat_gateway_id = aws_nat_gateway.this[0].id
  }
}

resource "aws_route_table_association" "private" {
  count          = local.create_vpc && var.enable_nat ? 1 : 0
  subnet_id      = aws_subnet.private[0].id
  route_table_id = aws_route_table.private[0].id
}

# The default security group of a VPC we create: no rules at all.
resource "aws_default_security_group" "this" {
  count  = local.create_vpc ? 1 : 0
  vpc_id = aws_vpc.this[0].id
}

# Instances: nothing in; out only HTTPS/HTTP (SSM, S3, packages).
resource "aws_security_group" "instances" {
  name        = "cactus-platform-tests-instances"
  description = "Test instances: no ingress"
  vpc_id      = local.vpc_id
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

# What the instances wait for: their way out exists before they boot, so the
# SSM agent registers at once.
resource "terraform_data" "network_ready" {
  input = [
    local.instance_subnet,
    one(aws_route_table_association.public[*].id),
    one(aws_route_table_association.private[*].id),
  ]
}
