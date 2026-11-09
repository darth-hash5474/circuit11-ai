"""Keep tests off the real spend ledger and away from any real API key."""
import os
import tempfile

os.environ["AGENTSHELF_DATA_DIR"] = tempfile.mkdtemp(prefix="shelf-test-")
os.environ.pop("ANTHROPIC_API_KEY", None)
