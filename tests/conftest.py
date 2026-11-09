"""Keep tests off the real spend ledger and away from any real API key."""
import os
import tempfile

# Never load the real .env (it holds real Anthropic/Stripe/Resend keys) during tests.
os.environ["AGENTSHELF_SKIP_DOTENV"] = "1"
os.environ["AGENTSHELF_DATA_DIR"] = tempfile.mkdtemp(prefix="shelf-test-")
os.environ["ANTHROPIC_API_KEY"] = ""
os.environ["AGENTSHELF_PUBLIC_URL"] = ""
os.environ["AGENTSHELF_SECURE_COOKIES"] = "0"
os.environ["STRIPE_SECRET_KEY"] = ""
os.environ["STRIPE_WEBHOOK_SECRET"] = ""
os.environ["RESEND_API_KEY"] = ""
os.environ["AGENTSHELF_ENABLE_LIVE_BILLING"] = "0"
# Fast password hashing in tests only; production keeps the strong default (2^15).
os.environ["AGENTSHELF_SCRYPT_N"] = "1024"
