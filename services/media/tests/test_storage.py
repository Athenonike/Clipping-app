from media.config import Settings
from media.storage import R2Key, presign_put


def test_keys_match_web_layout() -> None:
    # Same expectations as apps/web/src/lib/storage.test.ts
    assert R2Key.source("o1", "v1", "My Demo (final).MP4") == "orgs/o1/source/v1/My-Demo-final-.MP4"
    assert R2Key.normalized("o1", "v1") == "orgs/o1/source/v1/normalized.mp4"
    assert R2Key.submission("o1", "s1", "cut.mov") == "orgs/o1/submissions/s1/cut.mov"


def test_presign_put_offline() -> None:
    s = Settings(
        database_url="postgresql://x",
        r2_account_id="acct",
        r2_access_key_id="k",
        r2_secret_access_key="s",  # type: ignore[arg-type]
        r2_bucket="b",
        s3_endpoint_url=None,  # CI sets S3_ENDPOINT_URL for the integration job
    )
    url = presign_put("orgs/o1/source/v1/a.mp4", "video/mp4", settings=s)
    assert url.startswith("https://acct.r2.cloudflarestorage.com/b/orgs/o1/source/v1/a.mp4?")
    assert "X-Amz-Signature=" in url
