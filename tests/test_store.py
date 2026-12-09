from src.store import MemoryStore


def test_memory_store_queue_read_and_archive_semantics():
    store = MemoryStore()
    msg1 = store.enqueue_remediation_proposal({"thread_id": "t1"})
    msg2 = store.enqueue_remediation_proposal({"thread_id": "t2"})

    assert msg1 == 1
    assert msg2 == 2

    first_read = store.read_and_archive_proposal(msg1)
    second_read = store.read_and_archive_proposal(msg1)
    remaining = store.read_and_archive_proposal(msg2)

    assert first_read == {"thread_id": "t1"}
    assert second_read is None
    assert remaining == {"thread_id": "t2"}
