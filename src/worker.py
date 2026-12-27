import logging
import os
from contextlib import closing
from datetime import datetime, timezone
from functools import lru_cache
from hashlib import sha256

from jobs import MAX_FILE_BYTES, Job, summarize_csv

logger = logging.getLogger(__name__)
logger.setLevel(logging.INFO)


def process_job(job, s3, dynamodb, bucket, table_name, fail_demo_jobs):
    if fail_demo_jobs and job.demo_failure:
        raise RuntimeError("Demo failure is enabled for this job")

    response = s3.get_object(Bucket=bucket, Key=job.object_key)
    with closing(response["Body"]) as body:
        content = body.read(MAX_FILE_BYTES + 1)
    if len(content) > MAX_FILE_BYTES:
        raise ValueError("CSV exceeds the 1 MiB demo limit")
    if sha256(content).hexdigest() != job.content_sha256:
        raise ValueError("CSV checksum does not match the job")

    summary = summarize_csv(content)
    item = {
        "job_id": {"S": job.job_id},
        "object_key": {"S": job.object_key},
        "processed_at": {"S": datetime.now(timezone.utc).isoformat()},
        **{name: {"N": str(value)} for name, value in summary.items()},
    }
    try:
        dynamodb.put_item(
            TableName=table_name,
            Item=item,
            ConditionExpression="attribute_not_exists(job_id)",
        )
    except dynamodb.exceptions.ConditionalCheckFailedException:
        logger.info("duplicate_job job_id=%s", job.job_id)
        return

    logger.info(
        "job_completed job_id=%s valid_rows=%s invalid_rows=%s",
        job.job_id,
        summary["valid_rows"],
        summary["invalid_rows"],
    )


def handle_batch(event, s3, dynamodb, bucket, table_name, fail_demo_jobs=False):
    failures = []
    for message in event["Records"]:
        message_id = message["messageId"]
        job_id = "-"
        try:
            job = Job.from_json(message["body"])
            job_id = job.job_id
            process_job(job, s3, dynamodb, bucket, table_name, fail_demo_jobs)
        except Exception:
            # SQS must retry this message while deleting any successful neighbors.
            logger.exception("job_failed message_id=%s job_id=%s", message_id, job_id)
            failures.append({"itemIdentifier": message_id})
    return {"batchItemFailures": failures}


@lru_cache(maxsize=1)
def aws_clients():
    import boto3

    return boto3.client("s3"), boto3.client("dynamodb")


def lambda_handler(event, context):
    return handle_batch(
        event,
        *aws_clients(),
        bucket=os.environ["INPUT_BUCKET"],
        table_name=os.environ["RESULTS_TABLE"],
        fail_demo_jobs=os.environ.get("FAIL_DEMO_JOBS") == "true",
    )
