import pytest
from fastapi.testclient import TestClient

from finance_quant.web import version
from support.fakes import make_app

REVISION = "1234567890abcdef1234567890abcdef12345678"


@pytest.mark.parametrize(
    ("metadata", "build_kind", "release", "revision"),
    [
        (f"v0.4.1\n{REVISION}\n", "release", "v0.4.1", REVISION),
        (f"v0.5.0-rc.1\n{REVISION}\n", "release", "v0.5.0-rc.1", REVISION),
        (f"development\n{REVISION}\n", "development", None, REVISION),
        ("v0.4.1\n1234567\n", "unknown", None, None),
        ("unknown\n\n", "unknown", None, None),
        (None, "unknown", None, None),
    ],
)
def test_version_reports_embedded_identity_independently_of_health_and_openapi(
    tmp_path, monkeypatch, metadata, build_kind, release, revision
):
    manifest = tmp_path / "_build_identity"
    monkeypatch.setattr(version, "_BUILD_IDENTITY_PATH", manifest)
    monkeypatch.setenv("APP_BUILD_VERSION", "v9.9.9")
    monkeypatch.setenv("APP_SOURCE_REVISION", "a" * 40)
    if metadata is not None:
        manifest.write_text(metadata, encoding="ascii")
    data, runs = tmp_path / "data", tmp_path / "runs"
    app = make_app(runs, data, database_probe=lambda: pytest.fail("Version read must not probe the database"))
    client = TestClient(app)

    response = client.get("/api/v1/version")
    assert response.status_code == 200
    assert response.json() == {"build_kind": build_kind, "release_version": release, "source_revision": revision}
    spec = client.get("/openapi.json").json()
    assert spec["info"]["version"] == "v1"
    assert spec["openapi"].startswith("3.")
    assert not data.exists() and not runs.exists()
