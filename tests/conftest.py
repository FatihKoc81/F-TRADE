import os
import tempfile

# Keep the test suite away from the real paper wallet database.
os.environ.setdefault("PAPER_DB_PATH", os.path.join(tempfile.mkdtemp(prefix="ftrade-test-"), "paper.sqlite3"))
