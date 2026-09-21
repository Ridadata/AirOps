# State is a LOCAL file, deliberately. A remote backend pointed at an emulator
# would demonstrate nothing about locking that the emulator does not also fake,
# and ADR-033 is explicit that this environment buys workflow fluency rather
# than a production-shaped state story. The real backend arrives with the real
# provider.

terraform {
  required_version = ">= 1.9"

  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "~> 6.0"
    }
  }
}
