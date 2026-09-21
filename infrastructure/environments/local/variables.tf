variable "localstack_endpoint" {
  description = "LocalStack edge endpoint. One port serves every emulated API."
  type        = string
  default     = "http://127.0.0.1:4566"
}

variable "region" {
  description = "Nominal region. Arbitrary against an emulator; set to the EU region the corpus belongs to."
  type        = string
  default     = "eu-central-1"
}

variable "bucket_name" {
  description = "Raw-zone bucket name."
  type        = string
  default     = "airops-raw-local"
}
