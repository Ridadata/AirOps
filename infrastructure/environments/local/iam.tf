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
  # Write AND read, only into the raw prefix.
  #
  # CORRECTED. This statement granted `s3:PutObject` alone, above a comment
  # claiming "the collector never reads back what it uploaded". That was wrong
  # about the code: `Uploader.upload_one` calls `head_object` immediately after
  # the PUT, deliberately, because a PUT that returns 200 and stored nothing is
  # exactly the case a checkpoint must not record (ADR-034). HeadObject is
  # authorised by `s3:GetObject`, so the policy as written would have made every
  # upload a counted failure the moment anything enforced it.
  #
  # LocalStack does not enforce IAM, which is why the contradiction survived
  # review and was found only when moving to a provider that does. The lesson is
  # in ADR-040: a policy nothing enforces is a document, not a control.
  #
  # Read-back verification and a write-only credential are mutually exclusive.
  # Verification wins, because it is what makes the checkpoint trustworthy.
  statement {
    sid    = "WriteAndVerifySegments"
    effect = "Allow"
    actions = [
      "s3:PutObject",
      # HeadObject, for the size check that follows every upload.
      "s3:GetObject",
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
  name = "airops-collector-write-only-local"
  # "No delete" is the claim that survives. "No read" did not -- see the
  # statement above.
  description = "Write spool segments into the raw prefix, and read them back to verify. Never delete."
  policy      = data.aws_iam_policy_document.collector_write_only.json
}

resource "aws_iam_role_policy_attachment" "collector" {
  role       = aws_iam_role.collector.name
  policy_arn = aws_iam_policy.collector_write_only.arn
}
