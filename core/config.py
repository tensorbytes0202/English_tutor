"""Settings from the environment. A local .env file (never committed) is read first; real environment variables win."""
from pathlib import Path

from dotenv import load_dotenv

load_dotenv(Path(__file__).parent.parent / ".env")
