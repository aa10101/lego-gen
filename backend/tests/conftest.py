import os
import tempfile

# Tests log into a throw-away folder, not the project's logs/.
os.environ.setdefault("LEGO_LOG_DIR", tempfile.mkdtemp(prefix="lego-test-logs-"))
