"""A tool-using support agent with paired, replayable evaluation."""

import os
from pathlib import Path

os.environ.setdefault("LOGURU_LEVEL", "WARNING")
os.environ.setdefault("TAU2_DATA_DIR", str(Path(__file__).parent / "data"))
os.environ.setdefault("LITELLM_LOCAL_MODEL_COST_MAP", "True")
