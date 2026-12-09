"""Create every DynamoDB table in DynamoDB Local, with their indexes and TTL attributes."""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

from webbpulse.dynamodb import TableResolver, create_tables

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from waxtrail.db import TABLES


def parse_args() -> argparse.Namespace:
    """Parse the prefix, endpoint and region for the local DynamoDB.

    Returns:
        The parsed arguments.
    """
    parser = argparse.ArgumentParser(description="Create the DynamoDB tables locally")
    parser.add_argument("--prefix", default=os.environ.get("DYNAMODB_TABLE_PREFIX", "waxtrail-local"))
    parser.add_argument("--endpoint-url", default=os.environ.get("DYNAMODB_ENDPOINT_URL", "http://localhost:8001"))
    parser.add_argument("--region", default=os.environ.get("AWS_DEFAULT_REGION", "us-west-2"))
    return parser.parse_args()


def create_local_tables(prefix: str, endpoint_url: str, region: str) -> list[str]:
    """Create every missing table and enable each declared TTL attribute.

    Existing tables are left alone, so the script is safe to rerun.

    Args:
        prefix: The table prefix.
        endpoint_url: The DynamoDB Local endpoint.
        region: The region the client signs for.

    Returns:
        The physical names of every table, created or already present.
    """
    os.environ.setdefault("AWS_ACCESS_KEY_ID", "local")
    os.environ.setdefault("AWS_SECRET_ACCESS_KEY", "local")
    client = TableResolver(prefix, region_name=region, endpoint_url=endpoint_url).client
    create_tables(client, TABLES, prefix)
    names = [spec.table_name(prefix) for spec in TABLES]
    for name in names:
        sys.stdout.write(f"ready {name}\n")
    return names


if __name__ == "__main__":
    arguments = parse_args()
    create_local_tables(arguments.prefix, arguments.endpoint_url, arguments.region)
