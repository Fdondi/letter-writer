"""Cost flush: no row is lost or inserted twice, whatever happens during or after the insert."""
import pytest

from letter_writer import cost_tracker as ct


class FakeRedis:
    """Just the Redis calls the cost tracker makes."""

    def __init__(self):
        self.lists, self.vals = {}, {}

    def exists(self, k):
        return int(k in self.lists or k in self.vals)

    def rename(self, a, b):
        self.lists[b] = self.lists.pop(a)

    def lrange(self, k, s, e):
        return list(self.lists.get(k, []))

    def rpush(self, k, v):
        self.lists.setdefault(k, []).append(v)

    def set(self, k, v, nx=False, ex=None):
        if nx and k in self.vals:
            return None
        self.vals[k] = v
        return True

    def delete(self, *keys):
        for k in keys:
            self.lists.pop(k, None)
            self.vals.pop(k, None)

    def incrbyfloat(self, k, amount):
        self.vals[k] = float(self.vals.get(k, 0)) + amount

    def sadd(self, *a):
        pass

    def expire(self, *a):
        pass

    def pipeline(self):
        redis = self

        class Pipe:
            def __init__(self):
                self.calls = []

            def __getattr__(self, name):
                return lambda *a: self.calls.append((name, a))

            def execute(self):
                for name, a in self.calls:
                    getattr(redis, name)(*a)

        return Pipe()


class FakeBigQuery:
    def __init__(self, on_insert=None, fail=False):
        self.batches, self.on_insert, self.fail = [], on_insert, fail

    def insert_rows_json(self, table_id, rows, row_ids=None):
        if self.on_insert:
            self.on_insert()
        if self.fail:
            raise RuntimeError("bigquery down")
        self.batches.append((rows, row_ids))
        return []


@pytest.fixture
def redis_env(monkeypatch):
    fake = FakeRedis()
    monkeypatch.setattr(ct, "_get_redis_client", lambda: fake)
    monkeypatch.setattr(ct, "_ensure_bigquery_table", lambda: True)
    return fake


def use_bigquery(monkeypatch, bq):
    monkeypatch.setattr(ct, "_get_bigquery_client", lambda: bq)


def test_row_tracked_during_flush_is_kept_for_next_flush(redis_env, monkeypatch):
    fake = redis_env
    ct._track_in_redis(fake, "u1", "extract", "openai", 0.5)
    ct._track_in_redis(fake, "u1", "draft", "openai", 0.25)
    bq = FakeBigQuery(on_insert=lambda: ct._track_in_redis(fake, "u1", "draft", "openai", 0.125))
    use_bigquery(monkeypatch, bq)

    result = ct.flush_costs_to_bigquery()

    assert result["status"] == "success" and result["rows_inserted"] == 2
    assert len(fake.lists[f"{ct.REDIS_PREFIX}requests"]) == 1  # the one that arrived mid-flush
    assert ct.FLUSHING_KEY not in fake.lists
    assert fake.vals[f"{ct.USER_PREFIX}u1:total"] == pytest.approx(0.125)  # pending total matches the row left


def test_failed_insert_is_retried_with_the_same_row_ids(redis_env, monkeypatch):
    fake = redis_env
    ct._track_in_redis(fake, "u1", "extract", "openai", 0.5)
    use_bigquery(monkeypatch, FakeBigQuery(fail=True))
    assert ct.flush_costs_to_bigquery()["status"] == "error"
    assert len(fake.lists[ct.FLUSHING_KEY]) == 1  # nothing lost

    ct._track_in_redis(fake, "u1", "draft", "openai", 0.25)  # a new row, while the old one waits
    bq = FakeBigQuery()
    use_bigquery(monkeypatch, bq)
    assert ct.flush_costs_to_bigquery()["rows_inserted"] == 1  # the retried row first
    assert ct.flush_costs_to_bigquery()["rows_inserted"] == 1  # then the new one
    ids = [i for _, row_ids in bq.batches for i in row_ids]
    assert len(set(ids)) == 2


def test_second_flush_waits_while_one_runs(redis_env, monkeypatch):
    fake = redis_env
    ct._track_in_redis(fake, "u1", "extract", "openai", 0.5)
    fake.vals[ct.FLUSH_LOCK_KEY] = "1"
    bq = FakeBigQuery()
    use_bigquery(monkeypatch, bq)

    assert ct.flush_costs_to_bigquery()["status"] == "skipped"
    assert bq.batches == []
    assert len(fake.lists[f"{ct.REDIS_PREFIX}requests"]) == 1


def test_memory_store_keeps_rows_added_during_flush(monkeypatch):
    monkeypatch.setattr(ct, "_get_redis_client", lambda: None)
    monkeypatch.setattr(ct, "_ensure_bigquery_table", lambda: True)
    with ct._memory_lock:
        ct._memory_store.update({"total": 0.0, "requests": [], "daily": {}, "users": {}, "services": {}})
    ct._track_in_memory("u1", "extract", "openai", 0.5)
    use_bigquery(monkeypatch, FakeBigQuery(on_insert=lambda: ct._track_in_memory("u1", "draft", "openai", 0.25)))

    assert ct.flush_costs_to_bigquery()["rows_inserted"] == 1
    assert [r["cost"] for r in ct._memory_store["requests"]] == [0.25]
    assert ct._memory_store["total"] == pytest.approx(0.25)
