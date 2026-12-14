import io
import unittest
from pathlib import Path

from app.ingest.checks import P4_CHECKS
from app.ingest.errors import Code, IngestError
from app.ingest.present import present_ids
from app.ingest.raw import prepare_raw
from app.ingest.reader import read_batch
from app.ingest.schema import parse_record

SAMPLES = Path(__file__).parents[2] / "samples"


def codes(name):
    with (SAMPLES / name).open("rb") as stream:
        items = read_batch(stream, 5000)
    found = []
    for item in items:
        try:
            if isinstance(item, IngestError):
                raise item
            parse_record(item, P4_CHECKS)
        except IngestError as error:
            found.append(error.code)
    return found


class Reader(unittest.TestCase):
    def test_hostile_file(self):
        data = b"\xef\xbb\xbf{}\n\xff\n" + b"x" * 300_000 + b"\n{}\n"
        items = read_batch(io.BytesIO(data), 10)
        self.assertEqual(items[0], {})
        self.assertEqual([items[1].code, items[2].code], [Code.INVALID_JSON, Code.LINE_TOO_LONG])
        self.assertEqual(items[3], {})

    def test_stops_after_the_limit(self):
        self.assertEqual(len(read_batch(io.BytesIO(b"{}\n" * 50), 10)), 11)


class Present(unittest.TestCase):
    def test_complete(self):
        ids, complete = present_ids([{"type": "invoice", "source_id": "I1", "bad": 1}])
        self.assertTrue(complete)
        self.assertEqual(ids["invoice"], {"I1"})

    def test_incomplete(self):
        for batch in ([], ["x"], [{"type": "nope", "source_id": "1"}], [{"type": "party"}]):
            with self.subTest(batch=batch):
                self.assertFalse(present_ids(batch)[1])


class Raw(unittest.TestCase):
    def test_scrub_and_cap(self):
        value = {"API-Key": 1, "a": [{"refresh_token": 2, "ok": 3}]}
        self.assertEqual(prepare_raw(value), {"a": [{"ok": 3}]})
        self.assertTrue(prepare_raw("x" * 70_000)["truncated"])
        for bad in ("a\x00", float("nan"), "\ud800"):
            self.assertIn("dropped", prepare_raw(bad))


class Samples(unittest.TestCase):
    def test_good_files(self):
        for name in ("p6_sample.jsonl", "p6_sample_changed.jsonl", "p6_sample_snapshot.jsonl"):
            with self.subTest(name):
                self.assertEqual(codes(name), [])

    def test_bad_file(self):
        self.assertEqual(
            codes("p6_sample_bad.jsonl"),
            [Code.PHONE_INVALID, Code.MONEY_PRECISION, Code.PLATFORM_OWNED_FIELD,
             Code.INVALID_JSON],
        )
