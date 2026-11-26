# A hard deadline for the machines: at terminate_at, EventBridge Scheduler
# terminates every instance of the run, whatever became of the run itself, of
# the computer that started it or of the operator's sign-in (an expired SSO
# session cannot destroy anything). full-run.sh always sets it (--max-hours).
#
# What outlives the deadline costs nothing by the hour: the network without its
# instances (their public addresses go with them), the bucket (expiring in 7
# days), the roles and the schedule itself. `destroy` still removes them. A Mac
# dedicated host is not released by it: it is billed 24 hours anyway.

variable "terminate_at" {
  description = "UTC time, YYYY-MM-DDThh:mm:ss, at which the instances are terminated whatever happens to the run. Empty: no deadline (a warning at every plan)"
  type        = string
  default     = ""
  validation {
    condition     = var.terminate_at == "" || can(regex("^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}$", var.terminate_at))
    error_message = "terminate_at: a UTC time as YYYY-MM-DDThh:mm:ss, or empty."
  }
}

locals {
  instance_ids = concat(aws_instance.ubuntu[*].id, [for w in aws_instance.windows : w.id], aws_instance.mac[*].id)
  deadline     = var.terminate_at != "" && length(local.instance_ids) > 0
}

check "deadline" {
  assert {
    condition     = var.terminate_at != "" || length(local.instance_ids) == 0
    error_message = "No terminate_at: nothing ends these instances if the run is cut short. full-run.sh sets it (--max-hours)."
  }
}

resource "aws_iam_role" "deadline" {
  count = local.deadline ? 1 : 0
  name  = "cactus-platform-tests-deadline"
  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Principal = { Service = "scheduler.amazonaws.com" }
      Action    = "sts:AssumeRole"
      Condition = { StringEquals = { "aws:SourceAccount" = data.aws_caller_identity.this.account_id } }
    }]
  })
}

# Only this run's instances.
resource "aws_iam_role_policy" "deadline" {
  count = local.deadline ? 1 : 0
  name  = "terminate-the-run"
  role  = aws_iam_role.deadline[0].id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect   = "Allow"
      Action   = "ec2:TerminateInstances"
      Resource = [for id in local.instance_ids : "arn:${data.aws_partition.this.partition}:ec2:${var.region}:${data.aws_caller_identity.this.account_id}:instance/${id}"]
    }]
  })
}

resource "aws_scheduler_schedule" "deadline" {
  count                        = local.deadline ? 1 : 0
  name                         = "cactus-platform-tests-deadline"
  schedule_expression          = "at(${var.terminate_at})"
  schedule_expression_timezone = "UTC"
  flexible_time_window {
    mode = "OFF"
  }
  target {
    arn      = "arn:${data.aws_partition.this.partition}:scheduler:::aws-sdk:ec2:terminateInstances"
    role_arn = aws_iam_role.deadline[0].arn
    input    = jsonencode({ InstanceIds = local.instance_ids })
    retry_policy {
      maximum_event_age_in_seconds = 3600
      maximum_retry_attempts       = 20
    }
  }
  depends_on = [aws_iam_role_policy.deadline]
}

output "terminate_at" {
  value = local.deadline ? "${var.terminate_at} UTC" : null
}
