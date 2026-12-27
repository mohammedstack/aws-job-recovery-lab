# AWS Job Recovery Lab

What happens when one bad job reaches a queue, or when a completed job gets delivered again? This lab uses a small CSV worker to demonstrate both cases on AWS. It isolates a failing job, raises an alarm when the job reaches a dead-letter queue, and preserves the original result on duplicate delivery.

![Local demo showing a failed job, replay, and duplicate delivery](docs/local-demo.gif)

The recording runs the Python worker with in-memory AWS adapters. The AWS walkthrough below is the live infrastructure exercise.

## Try it locally

Run these commands from the repository root with Python 3.12.

```bash
python3 scripts/demo_local.py
python3 -m unittest discover -s tests -v
```

The demo submits two jobs in the same batch. The healthy job produces **2 valid rows and 2 invalid rows** while the other job reports a failure. The failed job succeeds on replay. A second delivery leaves the stored result unchanged.

## Architecture

```mermaid
flowchart TD
    Demo["Demo CLI"] -->|uploads CSV| S3["S3 input bucket"]
    Demo -->|sends job ID and checksum| SQS["SQS source queue"]
    SQS -->|delivers a batch| Lambda["Python Lambda worker"]
    S3 -->|provides input CSV| Lambda
    Lambda -->|conditionally stores result| DB["DynamoDB"]
    SQS -->|retries exhausted| DLQ["Dead-letter queue"]
    DLQ -->|visible messages| Alarm["CloudWatch alarm"]
    DLQ -->|operator redrive| SQS
```

## Design decisions

- **Retry individual messages.** The worker returns the failed message IDs. That lets healthy messages in the same batch finish independently.
- **Keep the first result.** A DynamoDB conditional write saves the result only when the job ID is new. If Lambda writes a result and the message is delivered again, the second write leaves that result intact.
- **Verify the input.** Each message includes the CSV checksum. The worker checks it before processing so a job cannot silently use a different file.

## Run the AWS walkthrough

Use Python 3.12, Terraform 1.11 or newer, and AWS CLI v2. Authenticate to your AWS account and check the profile with `aws sts get-caller-identity`. Terraform defaults to Frankfurt (`eu-central-1`). Use a dedicated demo stack because redrive replays messages from its entire dead-letter queue.

**1. Deploy and trigger the failure**

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements-aws.txt
terraform -chdir=infra init
terraform -chdir=infra apply -var='demo_fail_jobs=true'
python scripts/demo_aws.py submit
python scripts/demo_aws.py wait-for-failure
```

The live script submits three jobs and marks one for failure. Two jobs should finish and the third should trigger the dead-letter queue alarm after its retries. Allow a few minutes for the queue and CloudWatch alarm.

**2. Recover the failed job**

```bash
terraform -chdir=infra apply
python scripts/demo_aws.py redrive
python scripts/demo_aws.py verify
```

The second apply turns off the fault. The verification step waits for all three results, sends another copy of the recovered job, and checks that the worker acknowledged the duplicate without changing the saved result.

**3. Remove the demo resources**

```bash
aws s3 rm "s3://$(terraform -chdir=infra output -raw input_bucket)/jobs/" --recursive
terraform -chdir=infra destroy
```

## Tests

The Python tests cover CSV validation, partial batch failure, replay, checksum mismatch, duplicate delivery, and malformed messages. GitHub Actions also checks Terraform formatting and configuration and runs infrastructure assertions with a mock AWS provider.

```bash
terraform -chdir=infra fmt -check -recursive
terraform -chdir=infra init -backend=false
terraform -chdir=infra validate
terraform -chdir=infra test
```
