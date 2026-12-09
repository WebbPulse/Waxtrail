"""Create the single DynamoDB table in DynamoDB Local, with its TTL attribute."""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

import boto3
from botocore.exceptions import ClientError

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from waxtrail.db import TTL_ATTRIBUTE, table_definition


def parse_args() -> argparse.Namespace:
    """Parse the prefix, endpoint and region for the local DynamoDB.

    Returns:
        The parsed arguments.
    """
    parser = argparse.ArgumentParser(description="Create the DynamoDB table locally")
    parser.add_argument("--prefix", default=os.environ.get("DYNAMODB_TABLE_PREFIX", "waxtrail-local"))
    parser.add_argument("--endpoint-url", default=os.environ.get("DYNAMODB_ENDPOINT_URL", "http://localhost:8001"))
    parser.add_argument("--region", default=os.environ.get("AWS_DEFAULT_REGION", "us-west-2"))
    return parser.parse_args()


def create_table(prefix: str, endpoint_url: str, region: str) -> str:
    """Create the table when it is missing and enable its TTL attribute.

    An existing table is left alone, so the script is safe to rerun.

    Args:
        prefix: The table prefix.
        endpoint_url: The DynamoDB Local endpoint.
        region: The region the client signs for.

    Returns:
        The physical table name.

    Raises:
        ClientError: When DynamoDB refuses the table for any reason but it existing already.
    """
    os.environ.setdefault("AWS_ACCESS_KEY_ID", "local")
    os.environ.setdefault("AWS_SECRET_ACCESS_KEY", "local")
    client = boto3.client("dynamodb", endpoint_url=endpoint_url, region_name=region)
    definition = table_definition(prefix)
    name = definition["TableName"]
    try:
        client.create_table(**definition)
        client.get_waiter("table_exists").wait(TableName=name)
    except ClientError as error:
        if error.response.get("Error", {}).get("Code") != "ResourceInUseException":
            raise
    ttl = client.describe_time_to_live(TableName=name).get("TimeToLiveDescription", {})
    if ttl.get("TimeToLiveStatus") not in {"ENABLED", "ENABLING"}:
        client.update_time_to_live(
            TableName=name,
            TimeToLiveSpecification={"Enabled": True, "AttributeName": TTL_ATTRIBUTE},
        )
    sys.stdout.write(f"ready {name}\n")
    return name


if __name__ == "__main__":
    arguments = parse_args()
    create_table(arguments.prefix, arguments.endpoint_url, arguments.region)
