"""Every domain on one application, for the test suite and a local uvicorn."""

from waxtrail.wiring import build_app

app = build_app()
