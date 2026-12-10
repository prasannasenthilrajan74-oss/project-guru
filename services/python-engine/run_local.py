"""Start the API with the local customer workspace explicitly enabled."""
from pathlib import Path
import os

import uvicorn

ENGINE_DIR = Path(__file__).resolve().parent
os.environ["LOCAL_WORKSPACE_ENABLED"] = "true"
uvicorn.run("app.main:app", app_dir=str(ENGINE_DIR), host="127.0.0.1", port=8001)
