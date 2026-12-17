"""Static guard against accidental unauthenticated LAN exposure by Compose."""

from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


def test_private_compose_binds_loopback_and_requires_hashed_auth_config():
    compose = (ROOT / "docker-compose.yml").read_text()
    assert '"127.0.0.1:8000:8000"' in compose
    assert "ORDER_API_KEY_HASHES_JSON: ${ORDER_API_KEY_HASHES_JSON:?" in compose
    assert '"0.0.0.0:8000:8000"' not in compose
    assert '"8000:8000"' not in compose


def test_private_compose_enforces_container_hardening():
    compose = (ROOT / "docker-compose.yml").read_text()
    dockerfile = (ROOT / "Dockerfile").read_text()

    assert 'user: "10001:10001"' in compose
    assert "init: true" in compose
    assert "read_only: true" in compose
    assert "cap_drop:\n      - ALL" in compose
    assert "no-new-privileges:true" in compose
    assert "pids_limit: 128" in compose
    assert "/tmp:rw,noexec,nosuid,nodev,size=64m,mode=1777" in compose
    assert "DATABASE_URL: sqlite:////data/orders.db" in compose
    assert "- order-data:/data" in compose
    assert "order-data: {}" in compose

    assert "mkdir -p /data" in dockerfile
    assert "chown 10001:10001 /data" in dockerfile
    assert "python:3.12-slim@sha256:" in dockerfile
    assert "COPY --chown=0:0 app ./app" in dockerfile
    assert "USER 10001:10001" in dockerfile
    assert "--require-hashes -r requirements.txt" in dockerfile
