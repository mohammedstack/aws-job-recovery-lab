import csv
import io
import json
import re
from dataclasses import asdict, dataclass
from decimal import Decimal, InvalidOperation
from uuid import UUID

MAX_FILE_BYTES = 1024 * 1024


@dataclass(frozen=True)
class Job:
    job_id: str
    content_sha256: str
    demo_failure: bool = False

    def __post_init__(self):
        if not isinstance(self.job_id, str) or str(UUID(self.job_id)) != self.job_id:
            raise ValueError("job_id must be a canonical UUID")
        if not isinstance(self.content_sha256, str) or not re.fullmatch(
            r"[0-9a-f]{64}", self.content_sha256
        ):
            raise ValueError("content_sha256 must be a lowercase SHA-256 digest")
        if type(self.demo_failure) is not bool:
            raise ValueError("demo_failure must be a boolean")

    @property
    def object_key(self):
        return f"jobs/{self.job_id}.csv"

    def to_json(self):
        return json.dumps(asdict(self))

    @classmethod
    def from_json(cls, body):
        fields = json.loads(body)
        if not isinstance(fields, dict):
            raise ValueError("job message must be a JSON object")
        return cls(**fields)


def valid_order(row):
    if len(row) != 2 or not row[0].strip():
        return False
    try:
        amount = Decimal(row[1].strip())
    except InvalidOperation:
        return False
    return amount.is_finite() and amount > 0


def summarize_csv(content):
    if len(content) > MAX_FILE_BYTES:
        raise ValueError("CSV exceeds the 1 MiB demo limit")
    stream = io.StringIO(content.decode("utf-8-sig"), newline="")
    rows = csv.reader(stream, strict=True)
    if next(rows, None) != ["order_id", "amount"]:
        raise ValueError("CSV must start with order_id,amount")

    valid_rows = 0
    invalid_rows = 0
    for row in rows:
        if not row:
            continue
        if valid_order(row):
            valid_rows += 1
        else:
            invalid_rows += 1
    return {"valid_rows": valid_rows, "invalid_rows": invalid_rows}
