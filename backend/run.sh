#!/bin/sh
set -eu

export PYTHONPATH="${LAMBDA_TASK_ROOT:-/var/task}${PYTHONPATH:+:${PYTHONPATH}}"
export AWS_LWA_PORT="${AWS_LWA_PORT:-${PORT:-8080}}"

exec python3 -m waxtrail.lambda_api
