import os
import tempfile

# Tests always use a throw-away SQLite DB and the in-memory cache, never cloud resources.
os.environ["DATABASE_URL"] = "sqlite:///" + os.path.join(tempfile.mkdtemp(), "test.db")
os.environ.pop("REDIS_URL", None)
os.environ["NOTIFY_MODE"] = "console"
os.environ["ROUTING_URL"] = "off"              # no call to the public routing server
os.environ.pop("LLM_BASE_URL", None)
