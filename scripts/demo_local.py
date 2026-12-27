import io
import logging
import sys
from copy import deepcopy
from hashlib import sha256
from pathlib import Path
from types import SimpleNamespace
from uuid import UUID

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from jobs import Job
from worker import handle_batch


class ConditionalCheckFailed(Exception):
    pass


class MemoryResults:
    exceptions = SimpleNamespace(ConditionalCheckFailedException=ConditionalCheckFailed)

    def __init__(self):
        self.items = {}

    def put_item(self, *, TableName, Item, ConditionExpression):
        if ConditionExpression != "attribute_not_exists(job_id)":
            raise ValueError("The test double expects the lab's conditional write")
        job_id = Item["job_id"]["S"]
        if job_id in self.items:
            raise ConditionalCheckFailed
        self.items[job_id] = deepcopy(Item)


class MemoryInputs:
    def __init__(self, objects):
        self.objects = objects

    def get_object(self, *, Bucket, Key):
        return {"Body": io.BytesIO(self.objects[Key])}


def message(message_id, job):
    return {"messageId": message_id, "body": job.to_json()}


def check(condition, failure):
    if not condition:
        raise RuntimeError(failure)


def run_demo():
    content = (ROOT / "examples" / "orders.csv").read_bytes()
    digest = sha256(content).hexdigest()
    healthy = Job(str(UUID(int=1)), digest)
    broken = Job(str(UUID(int=2)), digest, demo_failure=True)
    s3 = MemoryInputs({job.object_key: content for job in (healthy, broken)})
    results = MemoryResults()

    print("LOCAL DEMO  |  In-memory AWS adapters")
    print("01  Submit two CSV jobs in one SQS-shaped batch.")
    batch = {"Records": [message("broken", broken), message("healthy", healthy)]}
    response = handle_batch(batch, s3, results, "demo", "results", fail_demo_jobs=True)
    check(
        response == {"batchItemFailures": [{"itemIdentifier": "broken"}]},
        "Expected only the broken message to retry",
    )
    item = results.items[healthy.job_id]
    check(
        item["valid_rows"]["N"] == "2" and item["invalid_rows"]["N"] == "2",
        "Unexpected row counts",
    )
    print("    Healthy job stored its result: 2 valid rows, 2 invalid rows.")
    print("    Failed job reported for retry; healthy job omitted from retries.")

    print("02  Turn off the fault and replay the failed message.")
    replay = {"Records": [message("replayed", broken)]}
    replay_response = handle_batch(replay, s3, results, "demo", "results")
    check(replay_response == {"batchItemFailures": []}, "Replay failed")
    check(broken.job_id in results.items, "Replay did not persist a result")
    before_duplicate = deepcopy(results.items)
    print("    Replayed job stored its result. Two unique results now exist.")

    print("03  Deliver the recovered job a second time.")
    duplicate = {"Records": [message("duplicate", broken)]}
    duplicate_response = handle_batch(duplicate, s3, results, "demo", "results")
    check(duplicate_response == {"batchItemFailures": []}, "Duplicate was retried")
    check(results.items == before_duplicate, "Duplicate changed a stored result")
    print("    Conditional write preserved the original result. No duplicate.")
    print("PASS  |  Partial failure, recovery, and duplicate delivery verified.")


if __name__ == "__main__":
    logging.disable(logging.CRITICAL)
    run_demo()
