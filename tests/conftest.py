import pytest

from src.config import settings
from src.store import MemoryStore, reset_store_for_tests


@pytest.fixture(autouse=True)
def isolated_memory_store(request):
    if request.node.get_closest_marker("integration"):
        yield
        return

    reset_store_for_tests(MemoryStore())
    settings.kubenivarak_allow_unsigned = 1
    settings.slack_signing_secret = ""
    yield
    reset_store_for_tests(MemoryStore())
