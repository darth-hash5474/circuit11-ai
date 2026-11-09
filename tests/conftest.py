"""Keep tests off the real spend ledger and away from any real API key."""
import os
import tempfile

os.environ["AGENTSHELF_DATA_DIR"] = tempfile.mkdtemp(prefix="shelf-test-")
os.environ.pop("ANTHROPIC_API_KEY", None)
# Fast password hashing in tests only; production keeps the strong default (2^15).
os.environ["AGENTSHELF_SCRYPT_N"] = "1024"
