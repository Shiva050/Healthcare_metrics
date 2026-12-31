"""Ingestion Lambda: file classification and the skip / retry / re-upload rules."""
import hashlib

import pytest

import gdrive_to_s3_lambda as ingest

PBJ = "PBJ_Daily_Nurse_Staffing_Q2_2024.csv"
MODIFIED = "2024-06-15T10:30:00.000Z"


@pytest.mark.parametrize("name, expected", [
    (PBJ, ("PBJ_STAFFING", None)),
    ("NH_ProviderInfo_Oct2024.csv", ("NH_PROVIDER_INFO", "20241001")),
    ("NH_ProviderInfo_Jan2025 (1).csv", ("NH_PROVIDER_INFO", "20250101")),
])
def test_known_filenames(name, expected):
    assert ingest._classify_file(name) == expected


@pytest.mark.parametrize("name", [
    "random.csv", "NH_ProviderInfo_Xyz2024.csv", "NH_ProviderInfo_2024.csv",
])
def test_unknown_filenames_are_rejected(name):
    with pytest.raises(ValueError):
        ingest._classify_file(name)


class FakeTable:
    def __init__(self, item=None):
        self.item = item
        self.puts = []

    def get_item(self, Key):
        return {"Item": self.item} if self.item else {}

    def put_item(self, Item):
        self.puts.append(Item)


class FakeS3:
    def __init__(self):
        self.keys = []

    def put_object(self, Bucket, Key, Body, ContentType):
        self.keys.append(Key)


def run(monkeypatch, content=b"a,b\n1,2\n", record=None, names=(PBJ,)):
    table, s3 = FakeTable(record), FakeS3()

    class FakeDynamo:
        def Table(self, name):
            return table

    files = [{"id": f"id-{i}", "name": n, "modifiedTime": MODIFIED}
             for i, n in enumerate(names)]
    monkeypatch.setattr(ingest, "_get_drive_service", lambda: None)
    monkeypatch.setattr(ingest, "_list_csvs", lambda _: files)
    monkeypatch.setattr(ingest, "_download_file", lambda *_: content)
    monkeypatch.setattr(ingest, "_dynamodb", FakeDynamo())
    monkeypatch.setattr(ingest, "_s3", s3)
    return ingest.lambda_handler({}, None), table, s3


def ledger(content, status):
    return {"md5hash": hashlib.md5(content).hexdigest(), "merge_status": status}


def test_new_file_is_uploaded_and_marked_pending(monkeypatch):
    summary, table, s3 = run(monkeypatch)
    assert len(summary["processed"]) == 1
    assert table.puts[0]["merge_status"] == "PENDING"
    # The timestamp comes from Drive's modified time, not the clock.
    assert s3.keys[0].endswith("PBJ_Daily_Nurse_Staffing_Q2_2024_20240615_103000.csv")


def test_unchanged_and_merged_file_is_skipped(monkeypatch):
    body = b"same"
    summary, table, s3 = run(monkeypatch, body, ledger(body, "SUCCESS"))
    assert summary["skipped"] == [PBJ]
    assert not s3.keys and not table.puts


@pytest.mark.parametrize("status", ["PENDING", "FAILED"])
def test_unchanged_file_is_retried_if_the_merge_never_landed(monkeypatch, status):
    body = b"same"
    summary, _, s3 = run(monkeypatch, body, ledger(body, status))
    assert len(summary["processed"]) == 1
    assert len(s3.keys) == 1


def test_changed_file_is_reloaded(monkeypatch):
    summary, table, _ = run(monkeypatch, b"new", ledger(b"old", "SUCCESS"))
    assert len(summary["processed"]) == 1
    assert table.puts[0]["md5hash"] == hashlib.md5(b"new").hexdigest()


def test_one_bad_file_does_not_stop_the_rest(monkeypatch):
    summary, _, _ = run(monkeypatch, names=("mystery.csv", PBJ))
    assert [e["file"] for e in summary["errors"]] == ["mystery.csv"]
    assert [p["file"] for p in summary["processed"]] == [PBJ]
