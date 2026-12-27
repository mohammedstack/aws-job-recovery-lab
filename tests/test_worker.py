import csv
import unittest
from copy import deepcopy
from hashlib import sha256
from uuid import UUID

from scripts.demo_local import MemoryInputs, MemoryResults, message

from jobs import MAX_FILE_BYTES, Job, summarize_csv
from worker import handle_batch

CSV = b"order_id,amount\nA,10.00\nB,NaN\n"
DIGEST = sha256(CSV).hexdigest()


class CsvTests(unittest.TestCase):
    def test_counts_invalid_amounts_and_columns(self):
        content = (
            b"\xef\xbb\xbforder_id,amount\r\n"
            b'"N,01",12.50\r\nN2,\r\nN3,0\r\nN4,Infinity\r\n'
            b",2.00\r\nN5,1.00,extra\r\nN6\r\n\r\n"
        )
        self.assertEqual(summarize_csv(content), {"valid_rows": 1, "invalid_rows": 6})

    def test_rejects_bad_headers_malformed_csv_and_large_objects(self):
        inputs = (
            b"id,cost\nA,1\n",
            b'order_id,amount\n"unclosed,1\n',
            b" " * (MAX_FILE_BYTES + 1),
        )
        for content in inputs:
            with self.subTest(length=len(content)), self.assertRaises((ValueError, csv.Error)):
                summarize_csv(content)


class WorkerTests(unittest.TestCase):
    def setUp(self):
        self.healthy = Job(str(UUID(int=1)), DIGEST)
        self.broken = Job(str(UUID(int=2)), DIGEST, demo_failure=True)
        self.s3 = MemoryInputs({job.object_key: CSV for job in (self.healthy, self.broken)})
        self.results = MemoryResults()

    def handle(self, *messages, fail=False):
        return handle_batch(
            {"Records": list(messages)}, self.s3, self.results, "input", "results", fail
        )

    def test_partial_failure_then_replay(self):
        with self.assertLogs("worker", level="ERROR"):
            result = self.handle(
                message("broken", self.broken), message("healthy", self.healthy), fail=True
            )
        self.assertEqual(result, {"batchItemFailures": [{"itemIdentifier": "broken"}]})
        self.assertEqual(set(self.results.items), {self.healthy.job_id})
        self.assertEqual(self.handle(message("retried", self.broken)), {"batchItemFailures": []})
        self.assertEqual(set(self.results.items), {self.healthy.job_id, self.broken.job_id})

    def test_duplicate_preserves_the_original_item(self):
        self.handle(message("original", self.healthy))
        original_item = deepcopy(self.results.items[self.healthy.job_id])
        with self.assertLogs("worker", level="INFO") as logs:
            self.assertEqual(
                self.handle(message("duplicate", self.healthy)), {"batchItemFailures": []}
            )
        self.assertIn("duplicate_job", logs.output[0])
        self.assertEqual(self.results.items, {self.healthy.job_id: original_item})

    def test_checksum_mismatch_only_retries_the_changed_job(self):
        self.s3.objects[self.broken.object_key] = b"order_id,amount\nOTHER,99.00\n"
        with self.assertLogs("worker", level="ERROR"):
            result = self.handle(message("changed", self.broken), message("valid", self.healthy))
        self.assertEqual(result, {"batchItemFailures": [{"itemIdentifier": "changed"}]})
        self.assertEqual(set(self.results.items), {self.healthy.job_id})

    def test_invalid_message_does_not_block_its_neighbor(self):
        malformed = {"messageId": "invalid", "body": '{"job_id": "not-a-uuid"}'}
        with self.assertLogs("worker", level="ERROR"):
            result = self.handle(malformed, message("valid", self.healthy))
        self.assertEqual(result, {"batchItemFailures": [{"itemIdentifier": "invalid"}]})
        self.assertEqual(set(self.results.items), {self.healthy.job_id})


if __name__ == "__main__":
    unittest.main()
