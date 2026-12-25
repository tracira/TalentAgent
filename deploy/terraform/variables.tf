variable "region" {
  type    = string
  default = "us-east-1"
}

variable "app_instance_type" {
  type        = string
  default     = "m6i.xlarge"
  description = "Not a burstable (t) type: CPU credits would distort a load test."
}

variable "loadgen_instance_type" {
  type    = string
  default = "c6i.xlarge"
}

variable "loadgen_enabled" {
  type        = bool
  default     = true
  description = "false once the load tests are done."
}

variable "repo_url" {
  type    = string
  default = "https://github.com/tracira/TalentAgent.git"
}

variable "allowed_cidrs" {
  type        = list(string)
  default     = []
  description = "Addresses, besides the load generator, that may reach port 443."
}

variable "budget_usd" {
  type    = number
  default = 20
}

variable "budget_email" {
  type        = string
  description = "Who is told when spending passes half of the budget."
}

variable "notify_email" {
  type        = string
  default     = ""
  description = "Sends and receives the notification mail. Empty: notifications are only logged."
}

variable "auto_stop_hours" {
  type        = number
  default     = 8
  description = "Instances stop themselves this long after booting; 0 to leave them running."
}
