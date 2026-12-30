"""Load the installed runtime template directly for offline unit tests."""
from pathlib import Path
import sys

HARNESS = Path(__file__).resolve().parents[1] / "skills/setup-project-harness/assets/template/.harness"
sys.path.insert(0, str(HARNESS))
