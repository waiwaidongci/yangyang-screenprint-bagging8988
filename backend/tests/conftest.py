import sys
from pathlib import Path

# Make the backend package importable when pytest is run from backend/.
BACKEND = Path(__file__).resolve().parents[1]
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))
