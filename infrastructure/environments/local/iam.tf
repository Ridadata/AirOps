# The collector's write-only identity.
#
# READ THIS BEFORE TRUSTING ANY OF IT: LocalStack Community creates IAM
# resources but DOES NOT ENFORCE THEM. A request this policy forbids will still
# succeed against the emulator. Everything here is therefore about the SHAPE of
# the policy -- that it applies, and that its document says what it should --
# and nothing in this repository proves that any policy denies anything.
# ADR-033 states the same in prose; the tests assert only shape.
#
# It is still worth writing. The policy document is the artefact that gets
# reviewed, and expressing "the collector may write segments and may not read or
# delete them" in a form Terraform applies is the exercise, even where the
# emulator will not police it.

data "aws_iam_policy_document" "collector_assume" {
  statement {
    effect  = "Allow"
    actions = ["sts:AssumeRole"]

    principals {
      type        = "Service"
      identifiers = ["ec2.amazonaws.com"]
    }
  }
}

data "aws_iam_policy_document" "collector_write_only" {
  # Write, and only into the raw prefix. No GetObject: the collector never
  # reads back what it uploaded, and a credential that cannot read is a
  # credential worth less to whoever steals it.
  statement {
    sid    = "WriteSegmentsOnly"
    effect = "Allow"
    actions = [
      "s3:PutObject",
    ]
    resources = ["${module.raw_storage.bucket_arn}/${module.raw_storage.raw_prefix}*"]
  }

  # Deleting raw data is the one thing the collector must never do -- spec 22.2
  # says raw is never deleted to reclaim space. An explicit Deny says so in the
  # document even though this emulator will not act on it.
  statement {
    sid    = "NeverDeleteRaw"
    effect = "Deny"
    actions = [
      "s3:DeleteObject",
      "s3:DeleteObjectVersion",
    ]
    resources = ["${module.raw_storage.bucket_arn}/*"]
  }
}

resource "aws_iam_role" "collector" {
  name               = "airops-collector-local"
  assume_role_policy = data.aws_iam_policy_document.collector_assume.json
}

resource "aws_iam_policy" "collector_write_only" {
  name        = "airops-collector-write-only-local"
  description = "Write spool segments into the raw prefix. No read, no delete."
  policy      = data.aws_iam_policy_document.collector_write_only.json
}

resource "aws_iam_role_policy_attachment" "collector" {
  role       = aws_iam_role.collector.name
  policy_arn = aws_iam_policy.collector_write_only.arn
}
