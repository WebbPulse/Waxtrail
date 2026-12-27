"""The generic post-deploy API suite, re-exported so pytest collects it here.

The console is covered by `test_console.py` and `test_console_origin.py`, so the browser and
frontend groups, which sign in with an email and a password, are not collected.
"""

from webbpulse.e2e.suite import (
    TestAccessLogHealth,
    TestCoverage,
    TestHygiene,
    TestIdentity,
    TestReachability,
    TestRouteCoverage,
    TestRouteCut,
    pytest_generate_tests,
)

__all__ = [
    "TestAccessLogHealth",
    "TestCoverage",
    "TestHygiene",
    "TestIdentity",
    "TestReachability",
    "TestRouteCoverage",
    "TestRouteCut",
    "pytest_generate_tests",
]
