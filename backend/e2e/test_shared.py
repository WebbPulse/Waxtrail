"""The generic post-deploy API suite, re-exported so pytest collects it here.

Waxtrail has no frontend, so the browser and frontend groups are not collected.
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
