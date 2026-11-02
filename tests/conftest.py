import os

# The app loads .env, and existing variables win: this stops a developer's DEMO_MODE=1 reaching tests.
os.environ.setdefault("DEMO_MODE", "0")
