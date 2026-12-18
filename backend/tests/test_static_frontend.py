from importlib.metadata import version
from pathlib import Path

import httpx
import pytest
from fastapi import FastAPI

from app.core.config import Settings
from app.main import create_app, mount_frontend


def test_openapi_uses_package_metadata():
    info = create_app(Settings(mcp_enabled=False)).openapi()["info"]
    assert info == {"title": "inboxone", "version": version("inboxone")}


@pytest.mark.asyncio
async def test_frontend_serves_only_contained_files_and_has_fixed_spa_entry(tmp_path):
    static = tmp_path / "static"
    for folder in ("assets", "icons"):
        (static / folder).mkdir(parents=True)
    (static / "index.html").write_text("<html>inboxone</html>")
    (static / "assets" / "app.js").write_text("alert(1)")
    (static / "icons" / "app.svg").write_text("<svg/>")
    (static / "manifest.webmanifest").write_text("{}")
    outside = tmp_path / "outside.txt"
    outside.write_text("outside")
    (static / "assets" / "external.txt").symlink_to(outside)

    app = FastAPI()
    mount_frontend(app, static)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        assert (await client.get("/settings/accounts")).text == "<html>inboxone</html>"
        assert (await client.get("/assets/app.js")).text == "alert(1)"
        assert (await client.get("/icons/app.svg")).text == "<svg/>"
        assert (await client.get("/manifest.webmanifest")).json() == {}
        assert (await client.get("/assets/missing.js")).status_code == 404
        assert (await client.get("/assets/external.txt")).status_code == 404
        assert (await client.get("/%2e%2e/outside.txt")).status_code == 404
        for request in (client.get, client.post):
            response = await request("/api/unknown")
            assert response.status_code == 404
            assert response.json() == {"detail": "Not Found"}


@pytest.mark.asyncio
async def test_built_frontend_deep_links_and_assets():
    directory = Path(__file__).resolve().parents[2] / "frontend" / "dist"
    if not directory.is_dir():
        pytest.skip("Frontend bundle has not been built")
    app = FastAPI()
    mount_frontend(app, directory)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        for route in ("/", "/login", "/inbox", "/settings/accounts"):
            response = await client.get(route)
            assert response.status_code == 200
            assert response.content == (directory / "index.html").read_bytes()
        manifest = await client.get("/manifest.webmanifest")
        assert manifest.headers["content-type"] == "application/manifest+json"
        manifest_data = manifest.json()
        assert manifest_data["name"] == manifest_data["short_name"] == "inboxone"
        for icon in manifest_data["icons"]:
            assert (await client.get(icon["src"])).status_code == 200
        assert (await client.get("/favicon.svg")).status_code == 200
        for asset in (directory / "assets").iterdir():
            assert (await client.get(f"/assets/{asset.name}")).status_code == 200
        assert (await client.get("/assets/missing.js")).status_code == 404
        assert (await client.get("/api/unknown")).status_code == 404
