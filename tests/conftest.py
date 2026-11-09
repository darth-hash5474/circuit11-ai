"""Keep tests off the real spend ledger and away from any real API key."""
import os
import tempfile

# Never load the real .env (it holds real Anthropic/Stripe/Resend keys) during tests.
os.environ["CORTEXMODS_SKIP_DOTENV"] = "1"
os.environ["CORTEXMODS_DATA_DIR"] = tempfile.mkdtemp(prefix="shelf-test-")
os.environ["ANTHROPIC_API_KEY"] = ""
os.environ["CORTEXMODS_PUBLIC_URL"] = ""
os.environ["CORTEXMODS_SECURE_COOKIES"] = "0"
os.environ["STRIPE_SECRET_KEY"] = ""
os.environ["STRIPE_WEBHOOK_SECRET"] = ""
os.environ["RESEND_API_KEY"] = ""
os.environ["CORTEXMODS_ENABLE_LIVE_BILLING"] = "0"
# Fast password hashing in tests only; production keeps the strong default (2^15).
os.environ["CORTEXMODS_SCRYPT_N"] = "1024"
