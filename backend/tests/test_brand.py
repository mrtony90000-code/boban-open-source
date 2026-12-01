"""The name and icon can be changed without a build, and must be before others use the site."""

import importlib.util
import json
import zipfile
from pathlib import Path

import pytest

from workbench.entertainment import brand
from workbench.entertainment import platform_connection_extension as extension

ROOT = Path(__file__).resolve().parents[2]
PNG = b"\x89PNG\r\n\x1a\n" + b"0" * 20
SVG = b'<svg xmlns="http://www.w3.org/2000/svg"><circle r="4"/></svg>'

spec = importlib.util.spec_from_file_location("boban_run", ROOT / "scripts" / "run.py")
run = importlib.util.module_from_spec(spec)
spec.loader.exec_module(run)


@pytest.fixture
def pages(tmp_path):
    source = tmp_path / "built"
    (source / "assets").mkdir(parents=True)
    (source / "entertainment.html").write_text(
        '<title>播伴AI</title><link rel="icon" href="/icon.svg" type="image/svg+xml">'
    )
    (source / "assets" / "app.js").write_text('a="播伴AI助理";b="从播伴断开";c="直播伴侣"')
    (source / "assets" / "app.js.gz").write_bytes(b"old")
    (source / "manifest.webmanifest").write_text((ROOT / "frontend/public/manifest.webmanifest").read_text())
    (source / "icon.svg").write_bytes(SVG)
    return source


def test_the_name_is_replaced_but_not_inside_another_product_name():
    assert brand.brand("播伴AI助理 / 播伴 / 直播伴侣", "小星") == "小星助理 / 小星 / 直播伴侣"
    assert brand.brand("播伴AI", "播伴AI") == "播伴AI"


def test_names_that_could_break_a_page_are_refused():
    for name in ("小星", "My App", "小星·陪播", "a" * 20):
        assert brand.valid_name(name) == name
    for name in ("", " ", "a" * 21, "<b>", 'a"b', "a'b", "a`b", "a\\b", "${a}", "a\nb", "{昵称}", " a"):
        with pytest.raises(ValueError):
            brand.valid_name(name)


def test_icons_are_checked(tmp_path):
    for name, data in (("a.png", PNG), ("a.svg", SVG)):
        (tmp_path / name).write_bytes(data)
        assert brand.read_icon(tmp_path / name)[1] == data
    bad = {
        "b.png": SVG, "c.svg": b"<html></html>", "d.gif": b"GIF89a", "e.svg": b"",
        "f.svg": b"<svg><script>x</script></svg>", "g.svg": b"<svg onload = 'x'></svg>",
        "h.png": PNG + b"0" * brand.MAX_ICON,
    }
    for name, data in bad.items():
        (tmp_path / name).write_bytes(data)
        with pytest.raises(ValueError):
            brand.read_icon(tmp_path / name)
    with pytest.raises(ValueError):
        brand.read_icon(tmp_path / "missing.png")


def test_pages_get_the_name_and_icon_without_a_build(tmp_path, pages):
    target, icon = tmp_path / "branded", tmp_path / "mine.png"
    icon.write_bytes(PNG)
    assert brand.branded_frontend(pages, target, brand.DEFAULT_NAME, None) == pages
    copy = brand.branded_frontend(pages, target, "小星", icon)
    html = (copy / "entertainment.html").read_text()
    assert "<title>小星</title>" in html and 'href="/icon.png" type="image/png"' in html
    assert (copy / "assets/app.js").read_text() == 'a="小星助理";b="从小星断开";c="直播伴侣"'
    manifest = json.loads((copy / "manifest.webmanifest").read_text())
    assert manifest["name"] == manifest["short_name"] == "小星"
    assert manifest["icons"][0]["src"] == "/icon.png"
    assert (copy / "icon.png").read_bytes() == PNG and not (copy / "icon.svg").exists()
    assert not list(copy.rglob("*.gz"))  # an old compressed page would show the old name
    assert "播伴AI" in (pages / "entertainment.html").read_text()
    assert brand.branded_frontend(pages, target, "小星", icon) == copy
    (pages / "assets" / "app.js").write_text('a="播伴AI 2"')
    updated = brand.branded_frontend(pages, target, "小星", icon)
    assert updated != copy and not copy.exists()
    assert (updated / "assets/app.js").read_text() == 'a="小星 2"'


def test_other_people_never_get_the_default_name_or_icon(tmp_path, pages, monkeypatch):
    default = (ROOT / "frontend/public/icon.svg").read_bytes()
    for name in ("播伴AI", "我的播伴", "Boban", "my bo ban"):
        assert not brand.rebranded(name, SVG, default)
    assert not brand.rebranded("小星", None, default)
    assert not brand.rebranded("小星", default, default)
    assert brand.rebranded("小星", SVG, default)

    icon = tmp_path / "mine.svg"
    icon.write_bytes(SVG)
    monkeypatch.delenv("APP_ICON", raising=False)
    monkeypatch.setattr(brand, "NAME", "播伴AI")
    assert run.set_up_brand(pages, False, tmp_path / "out") == (pages.resolve(), "播伴AI")
    with pytest.raises(SystemExit):
        run.set_up_brand(pages, True, tmp_path / "out")
    monkeypatch.setattr(brand, "NAME", "小星")
    with pytest.raises(SystemExit):
        run.set_up_brand(pages, True, tmp_path / "out")
    monkeypatch.setenv("APP_ICON", str(icon))
    assert run.set_up_brand(pages, True, tmp_path / "out")[1] == "小星"
    monkeypatch.setenv("APP_ICON", "your-icon-file")
    assert brand.configured("APP_ICON") == ""


def test_the_browser_extension_uses_the_name(tmp_path, monkeypatch):
    monkeypatch.setattr(extension, "brand", lambda text: brand.brand(text, "小星"))
    built = extension.build_extension(
        ROOT / "extensions/boban-douyin", tmp_path, origin="http://127.0.0.1:8899",
        public_key=extension.make_public_key(),
    )
    with zipfile.ZipFile(built.package) as archive:
        text = "".join(archive.read(name).decode() for name in archive.namelist())
    assert "小星 账号连接助手" in text and "播伴" not in text


def test_the_container_is_for_this_machine_only():
    with pytest.raises(SystemExit):
        run.main(["--in-container", "--public-origin", "https://example.org"])
    compose = (ROOT / "docker-compose.yml").read_text()
    assert '"127.0.0.1:8899:8899"' in compose
    ignored = (ROOT / ".dockerignore").read_text().splitlines()
    assert {".env", ".git", ".data", "config/legal", "config/settings.json"} <= set(ignored)
