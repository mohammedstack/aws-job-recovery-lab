variable "aws_region" {
  description = "AWS region for the lab."
  type        = string
  default     = "eu-central-1"
}

variable "project_name" {
  description = "Resource name prefix. Use a distinct name for each stack."
  type        = string
  default     = "aws-job-recovery-lab"

  validation {
    condition     = can(regex("^[a-z][a-z0-9-]{2,23}$", var.project_name))
    error_message = "Use 3 to 24 lowercase letters, digits, or hyphens, beginning with a letter."
  }
}

variable "demo_fail_jobs" {
  description = "Intentionally fail only messages marked demo_failure."
  type        = bool
  default     = false
}
