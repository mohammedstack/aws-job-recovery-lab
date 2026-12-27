import argparse
import json
import subprocess
import sys
import time
from hashlib import sha256
from pathlib import Path
from uuid import uuid4

import boto3
from botocore.exceptions import ClientError

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from jobs import Job, summarize_csv

EXPECTED_COUNTS = {"valid_rows": 2, "invalid_rows": 2}


def terraform_outputs():
    command = ["terraform", f"-chdir={ROOT / 'infra'}", "output", "-json"]
    output = subprocess.run(command, check=True, capture_output=True, text=True)
    return {name: entry["value"] for name, entry in json.loads(output.stdout).items()}


def wait_for(description, check, timeout):
    print(f"Waiting for {description}…", flush=True)
    deadline = time.monotonic() + timeout
    while True:
        if result := check():
            return result
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError(f"Timed out waiting for {description}. Re-run this step to check again.")
        time.sleep(min(5, remaining))


class AwsDemo:
    def __init__(self, outputs, session):
        self.outputs = outputs
        self.s3 = session.client("s3")
        self.sqs = session.client("sqs")
        self.cloudwatch = session.client("cloudwatch")
        self.logs = session.client("logs")
        self.results = session.resource("dynamodb").Table(outputs["results_table"])

    def send(self, job):
        self.sqs.send_message(QueueUrl=self.outputs["jobs_queue_url"], MessageBody=job.to_json())

    def submit(self, jobs, content):
        if not self.outputs["demo_failure_enabled"]:
            raise ValueError("Enable the demo fault in Terraform before submitting these jobs.")

        for job in jobs:
            if sha256(content).hexdigest() != job.content_sha256:
                raise ValueError("The sample CSV changed since this run was created.")
            try:
                self.s3.put_object(
                    Bucket=self.outputs["input_bucket"],
                    Key=job.object_key,
                    Body=content,
                    ContentType="text/csv",
                    IfNoneMatch="*",
                    Metadata={"sha256": job.content_sha256},
                )
            except ClientError as error:
                if error.response["ResponseMetadata"]["HTTPStatusCode"] != 412:
                    raise
                existing = self.s3.head_object(
                    Bucket=self.outputs["input_bucket"], Key=job.object_key
                )
                if existing["Metadata"].get("sha256") != job.content_sha256:
                    raise ValueError(f"Input {job.object_key} exists with different content.") from error
            self.send(job)
            label = "fault enabled" if job.demo_failure else "healthy"
            print(f"Submitted {job.job_id} ({label})")

    def result(self, job):
        item = self.results.get_item(Key={"job_id": job.job_id}, ConsistentRead=True)
        return item.get("Item")

    def assert_counts(self, item, job):
        for field, expected in EXPECTED_COUNTS.items():
            if item.get(field) != expected:
                raise ValueError(f"{job.job_id} has an unexpected {field} count.")

    def alarm_state(self):
        alarms = self.cloudwatch.describe_alarms(AlarmNames=[self.outputs["dlq_alarm_name"]])
        states = alarms["MetricAlarms"]
        return states[0]["StateValue"] if states else "MISSING"

    def wait_for_failure(self, jobs, timeout):
        def failure_confirmed():
            for job in jobs:
                item = self.result(job)
                if job.demo_failure:
                    if item:
                        raise ValueError("The job marked for failure already completed.")
                else:
                    if not item:
                        return False
                    self.assert_counts(item, job)

            response = self.sqs.get_queue_attributes(
                QueueUrl=self.outputs["dlq_url"], AttributeNames=["ApproximateNumberOfMessages"]
            )
            visible = int(response["Attributes"]["ApproximateNumberOfMessages"])
            return visible > 0 and self.alarm_state() == "ALARM"

        wait_for("the healthy results, a visible DLQ message, and the alarm", failure_confirmed, timeout)
        print("Healthy jobs completed. A failed job is in the DLQ and CloudWatch is in ALARM.")

    def redrive(self):
        if self.outputs["demo_failure_enabled"]:
            raise ValueError("Turn off the demo fault with Terraform before redriving.")
        task = self.sqs.start_message_move_task(
            SourceArn=self.outputs["dlq_arn"],
            DestinationArn=self.outputs["jobs_queue_arn"],
            MaxNumberOfMessagesPerSecond=2,
        )
        print(f"Started SQS redrive task {task['TaskHandle']}")

    def verify(self, jobs, timeout):
        def completed():
            results = {}
            for job in jobs:
                item = self.result(job)
                if not item:
                    return False
                self.assert_counts(item, job)
                results[job.job_id] = item
            return results

        originals = wait_for("all results after replay", completed, timeout)
        recovered = next(job for job in jobs if job.demo_failure)
        started = int(time.time() * 1000)
        self.send(recovered)

        def duplicate_logged():
            events = self.logs.get_paginator("filter_log_events").paginate(
                logGroupName=self.outputs["worker_log_group"],
                startTime=started,
                filterPattern=f'"duplicate_job job_id={recovered.job_id}"',
            )
            return any(page["events"] for page in events)

        wait_for("the worker to acknowledge the duplicate delivery", duplicate_logged, timeout)
        if self.result(recovered) != originals[recovered.job_id]:
            raise ValueError("The duplicate changed the stored result.")
        print(
            f"PASS: {len(originals)} jobs have verified results. "
            "The duplicate was acknowledged and the original result stayed intact."
        )


def load_run(path, queue_url, content, new):
    if new and not path.exists():
        digest = sha256(content).hexdigest()
        jobs = [Job(str(uuid4()), digest, demo_failure=index == 2) for index in range(3)]
        manifest = {"queue_url": queue_url, "jobs": [json.loads(job.to_json()) for job in jobs]}
        with path.open("x", encoding="utf-8") as file:
            json.dump(manifest, file, indent=2)
            file.write("\n")
        return jobs

    manifest = json.loads(path.read_text(encoding="utf-8"))
    if manifest["queue_url"] != queue_url:
        raise ValueError("The run file belongs to a different source queue.")
    jobs = [Job(**fields) for fields in manifest["jobs"]]
    if len(jobs) != 3 or len({job.job_id for job in jobs}) != 3:
        raise ValueError("The run file must contain three distinct jobs.")
    if sum(job.demo_failure for job in jobs) != 1:
        raise ValueError("The run file must contain exactly one job marked for failure.")
    return jobs


def main():
    parser = argparse.ArgumentParser(description="Run the recovery demo on a dedicated AWS stack.")
    parser.add_argument("step", choices=("submit", "wait-for-failure", "redrive", "verify"))
    parser.add_argument("--run-file", type=Path, default=ROOT / ".demo-run.json")
    parser.add_argument("--timeout", type=int, default=600, help="Poll timeout in seconds.")
    args = parser.parse_args()
    if args.timeout <= 0:
        parser.error("--timeout must be positive")

    outputs = terraform_outputs()
    session = boto3.Session(region_name=outputs["aws_region"])
    demo = AwsDemo(outputs, session)
    content = (ROOT / "examples" / "orders.csv").read_bytes()
    if summarize_csv(content) != EXPECTED_COUNTS:
        raise ValueError("The demo fixture no longer has the expected row counts.")
    jobs = load_run(args.run_file, outputs["jobs_queue_url"], content, new=args.step == "submit")
    if args.step == "submit":
        demo.submit(jobs, content)
    elif args.step == "wait-for-failure":
        demo.wait_for_failure(jobs, args.timeout)
    elif args.step == "redrive":
        demo.redrive()
    else:
        demo.verify(jobs, args.timeout)


if __name__ == "__main__":
    try:
        main()
    except subprocess.CalledProcessError as error:
        sys.exit(error.stderr.strip() or str(error))
    except (OSError, ValueError, TimeoutError, ClientError) as error:
        sys.exit(str(error))
