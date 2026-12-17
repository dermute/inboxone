from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.main import mount_frontend


def test_frontend_serves_only_contained_files_and_has_fixed_spa_entry(tmp_path):
    static = tmp_path / "static"
    for folder in ("assets", "icons"):
        (static / folder).mkdir(parents=True)
    (static / "index.html").write_text("<html>InboxOne</html>")
    (static / "assets" / "app.js").write_text("alert(1)")
    (static / "icons" / "app.svg").write_text("<svg/>")
    (static / "manifest.webmanifest").write_text("{}")
    outside = tmp_path / "outside.txt"
    outside.write_text("outside")
    (static / "assets" / "external.txt").symlink_to(outside)

    app = FastAPI()
    mount_frontend(app, static)
    client = TestClient(app)
    assert client.get("/settings/accounts").text == "<html>InboxOne</html>"
    assert client.get("/assets/app.js").text == "alert(1)"
    assert client.get("/icons/app.svg").text == "<svg/>"
    assert client.get("/manifest.webmanifest").json() == {}
    assert client.get("/assets/missing.js").status_code == 404
    assert client.get("/assets/external.txt").status_code == 404
    assert client.get("/%2e%2e/outside.txt").status_code == 404
    for request in (client.get, client.post):
        response = request("/api/unknown")
        assert response.status_code == 404
        assert response.json() == {"detail": "Not Found"}


def test_built_frontend_deep_links_and_assets():
    directory = Path(__file__).resolve().parents[2] / "frontend" / "dist"
    if not directory.is_dir():
        pytest.skip("Frontend bundle has not been built")
    app = FastAPI()
    mount_frontend(app, directory)
    client = TestClient(app)
    for route in ("/", "/login", "/inbox", "/settings/accounts"):
        response = client.get(route)
        assert response.status_code == 200
        assert response.content == (directory / "index.html").read_bytes()
    manifest = client.get("/manifest.webmanifest")
    assert manifest.headers["content-type"] == "application/manifest+json"
    for icon in manifest.json()["icons"]:
        assert client.get(icon["src"]).status_code == 200
    assert client.get("/favicon.svg").status_code == 200
    for asset in (directory / "assets").iterdir():
        assert client.get(f"/assets/{asset.name}").status_code == 200
    assert client.get("/assets/missing.js").status_code == 404
    assert client.get("/api/unknown").status_code == 404
