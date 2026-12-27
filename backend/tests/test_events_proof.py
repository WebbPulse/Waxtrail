"""`GET /v1/streams/{organization_id}/proof` over moto: proofs that verify, tenant scope and 404s."""

from __future__ import annotations

import base64
from datetime import date
from typing import TYPE_CHECKING, Any

import pytest
from botocore.exceptions import ClientError
from botocore.stub import Stubber
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.serialization import load_der_public_key

from waxtrail.domains.events.proof_router import NO_PROOF, DailyRoots, ProofResponse, daily_roots
from waxtrail.root_job import StreamLeaf, manifest_key, verify_proof
from waxtrail.sealing import get_keyring

from .tenants import TENANT_A, TENANT_B, TENANT_C, TENANT_SHREDDED, TENANT_X
from .test_events_ingest import bearer, make_event, post
from .test_root_job import BUCKET, DAY, checkpoint, head, job, kms, s3, signed_root, signer

if TYPE_CHECKING:
    import httpx2
    from fastapi.testclient import TestClient
    from mypy_boto3_dynamodb.service_resource import Table
    from mypy_boto3_kms import KMSClient
    from mypy_boto3_s3 import S3Client

    from waxtrail.root_job import KmsRootSigner

__all__ = ["kms", "s3", "signer"]

READ = ("events:read",)


def use_roots(client: TestClient, s3: S3Client) -> None:
    """Serve the proof route from the test bucket.

    Args:
        client: The test client.
        s3: The S3 client over the mocked bucket.
    """
    app: Any = client.app
    app.dependency_overrides[daily_roots] = lambda: DailyRoots(s3, BUCKET)


def get_proof(
    client: TestClient, tenant_id: str = TENANT_A, organization_id: str = "ws_1", day: str = DAY.isoformat()
) -> httpx2.Response:
    """Call the proof route with a read key.

    Args:
        client: The test client.
        tenant_id: The tenant whose key is presented.
        organization_id: The organization in the path.
        day: The `date` query parameter.

    Returns:
        The response.
    """
    return client.get(f"/v1/streams/{organization_id}/proof", headers=bearer(tenant_id, READ), params={"date": day})


def anchor(client: TestClient, s3: S3Client, signer: KmsRootSigner, *tenants: str) -> None:
    """Store one event per tenant in `ws_1`, checkpoint them, and write the day's root.

    Args:
        client: The test client.
        s3: The S3 client.
        signer: The root signer.
        *tenants: The tenants to write for.
    """
    for tenant_id in tenants:
        assert post(client, bearer(tenant_id), [make_event()]).status_code == 200
    checkpoint(s3)
    job(s3, signer).run(DAY)


def test_the_served_proof_verifies_against_the_signed_root(
    client: TestClient, s3: S3Client, kms: KMSClient, signer: KmsRootSigner
) -> None:
    """Each caller's proof leads its own leaf to the signed root_hash, and the signature checks out."""
    anchor(client, s3, signer, TENANT_A, TENANT_B, TENANT_C)
    use_roots(client, s3)
    stored = signed_root(s3)
    public = load_der_public_key(kms.get_public_key(KeyId=signer.key_id)["PublicKey"])
    assert isinstance(public, ec.EllipticCurvePublicKey)

    for tenant_id in (TENANT_A, TENANT_B, TENANT_C):
        response = get_proof(client, tenant_id)

        assert response.status_code == 200, response.text
        body = ProofResponse.model_validate_json(response.text)
        assert body.organization_id == "ws_1"
        assert body.statement == stored.statement
        assert body.signature == stored.signature
        assert verify_proof(body.proof, head(tenant_id), body.statement.root_hash)
        public.verify(base64.b64decode(body.signature.value), body.statement.body(), ec.ECDSA(hashes.SHA256()))


def test_a_proof_for_other_fields_does_not_verify(client: TestClient, s3: S3Client, signer: KmsRootSigner) -> None:
    """The served proof is for the caller's exact leaf; another tenant's fields do not verify with it."""
    anchor(client, s3, signer, TENANT_A, TENANT_B)
    use_roots(client, s3)

    body = ProofResponse.model_validate_json(get_proof(client, TENANT_A).text)

    leaf = head(TENANT_A)
    forged = StreamLeaf(tenant_id=TENANT_B, organization_id=leaf.organization_id, seq=leaf.seq, hash=leaf.hash)
    assert not verify_proof(body.proof, forged, body.statement.root_hash)


def test_a_caller_never_receives_another_tenants_stream(
    client: TestClient, s3: S3Client, signer: KmsRootSigner
) -> None:
    """The tenant comes from the key: the same organization id names the caller's own stream or nothing."""
    anchor(client, s3, signer, TENANT_A, TENANT_B)
    use_roots(client, s3)

    response = get_proof(client, TENANT_B)
    assert response.status_code == 200
    assert response.json()["proof"]["leaf"]["tenant_id"] == TENANT_B

    outsider = get_proof(client, TENANT_X)
    assert outsider.status_code == 404
    assert outsider.json()["message"] == NO_PROOF
    assert TENANT_A not in outsider.text


def test_the_route_requires_a_read_key(client: TestClient, s3: S3Client, signer: KmsRootSigner) -> None:
    """No key is a 401 and a key without events:read is a 403."""
    anchor(client, s3, signer, TENANT_A)
    use_roots(client, s3)
    path = "/v1/streams/ws_1/proof"

    assert client.get(path, params={"date": DAY.isoformat()}).status_code == 401
    assert client.get(path, headers=bearer(TENANT_A), params={"date": DAY.isoformat()}).status_code == 403


def test_a_shredded_tenant_gets_404(client: TestClient, s3: S3Client, signer: KmsRootSigner) -> None:
    """A tenant shredded before the root was built has only a bare hash in the tree, so no proof."""
    for tenant_id in (TENANT_A, TENANT_SHREDDED):
        assert post(client, bearer(tenant_id), [make_event()]).status_code == 200
    checkpoint(s3)
    key = bearer(TENANT_SHREDDED, READ)
    get_keyring().shred(TENANT_SHREDDED)
    job(s3, signer).run(DAY)
    use_roots(client, s3)

    response = client.get("/v1/streams/ws_1/proof", headers=key, params={"date": DAY.isoformat()})

    assert response.status_code == 404
    assert response.json()["message"] == NO_PROOF


def test_a_stream_with_no_leaf_that_day_gets_404(client: TestClient, s3: S3Client, signer: KmsRootSigner) -> None:
    """Another organization of the same tenant, or a day with no root, has no proof."""
    anchor(client, s3, signer, TENANT_A)
    use_roots(client, s3)

    assert get_proof(client, organization_id="ws_other").status_code == 404
    assert get_proof(client, day="2026-12-08").status_code == 404


def test_a_manifest_without_its_signed_root_is_not_served(
    client: TestClient, s3: S3Client, signer: KmsRootSigner
) -> None:
    """A day whose run stopped between the manifest and the signature has no proof to serve."""
    anchor(client, s3, signer, TENANT_A)
    use_roots(client, s3)
    unsigned = date(2026, 12, 10)
    body = s3.get_object(Bucket=BUCKET, Key=manifest_key(DAY))["Body"].read()
    s3.put_object(Bucket=BUCKET, Key=manifest_key(unsigned), Body=body, IfNoneMatch="*")

    assert get_proof(client, day=unsigned.isoformat()).status_code == 404


def test_access_denied_reads_as_no_root(s3: S3Client) -> None:
    """Without ListBucket, S3 answers a missing key with AccessDenied, which is a missing root."""
    stubber = Stubber(s3)
    stubber.add_client_error("get_object", service_error_code="AccessDenied", http_status_code=403)

    with stubber:
        assert DailyRoots(s3, BUCKET).read(DAY) is None


def test_other_s3_errors_propagate(s3: S3Client) -> None:
    """A throttle or outage is not mistaken for a missing root."""
    stubber = Stubber(s3)
    stubber.add_client_error("get_object", service_error_code="SlowDown", http_status_code=503)

    with stubber, pytest.raises(ClientError, match="SlowDown"):
        DailyRoots(s3, BUCKET).read(DAY)


def test_an_unconfigured_bucket_is_503(client: TestClient, table: Table) -> None:
    """Off a deployment there is no checkpoint bucket, so the route is unavailable."""
    _ = table
    response = client.get("/v1/streams/ws_1/proof", headers=bearer(TENANT_A, READ), params={"date": DAY.isoformat()})

    assert response.status_code == 503


def test_a_malformed_date_is_422(client: TestClient, s3: S3Client) -> None:
    """The date must be `YYYY-MM-DD`."""
    use_roots(client, s3)

    assert get_proof(client, day="yesterday").status_code == 422
