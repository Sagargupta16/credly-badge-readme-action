"""Tests for update-credly-badges.py (no network: every fetch is stubbed)."""

import base64
import hashlib
import importlib.util
import io
import json
import subprocess
import sys
import urllib.error
import xml.etree.ElementTree as ET
from datetime import date
from itertools import pairwise
from pathlib import Path

import pytest

spec = importlib.util.spec_from_file_location(
    "update_credly_badges", Path(__file__).parent / "update-credly-badges.py"
)
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)


def make_badge(
    name, badge_id="abc-123", image_url="https://images.credly.com/images/x/y.png"
):
    return {"id": badge_id, "badge_template": {"name": name, "image_url": image_url}}


def test_categorize_badges():
    cert = make_badge("AWS Certified Solutions Architect")
    prof = make_badge("Partner: Technical Accredited")
    know = make_badge("Cloud Practitioner Essentials")

    certs, professional, knowledge = mod.categorize_badges([cert, prof, know])

    assert certs == [cert]
    assert professional == [prof]
    assert knowledge == [know]


def test_categorize_cert_wins_over_professional():
    badge = make_badge("Certified Partner: Technical")
    certs, professional, knowledge = mod.categorize_badges([badge])
    assert certs == [badge]
    assert not professional
    assert not knowledge


def test_badge_to_html_sizes_and_escapes():
    badge = make_badge('AI "Expert" <Pro>', badge_id="id-1")
    tag = mod.badge_to_html(badge, size=100)

    assert "images.credly.com/size/100x100/images/" in tag
    assert 'href="https://www.credly.com/badges/id-1"' in tag
    assert "AI &quot;Expert&quot; &lt;Pro&gt;" in tag
    assert "<Pro>" not in tag


def test_badge_to_html_keeps_a_badge_on_one_line():
    badge = make_badge("AI\r\n\n[x](https://e.example)") | {"link": "https://a\nb"}

    tag = mod.badge_to_html(badge, size=100)

    assert "\n" not in tag
    assert "\r" not in tag
    assert 'title="AI [x](https://e.example)"' in tag


def test_generate_section_skips_empty_categories():
    knowledge = make_badge("Cloud Practitioner Essentials", badge_id="k-1")

    section = mod.generate_section([], [], [knowledge])

    assert "Industry Certifications" not in section
    assert "Professional & Partner Badges" not in section
    assert "Knowledge & Learning Badges" in section
    # No stray blank line before the first rendered heading
    assert not section.startswith("\n")


def test_generate_section_renders_all_categories():
    cert = make_badge("AWS Certified Solutions Architect", badge_id="c-1")
    prof = make_badge("Partner: Technical", badge_id="p-1")
    know = make_badge("Cloud Practitioner Essentials", badge_id="k-1")

    section = mod.generate_section([cert], [prof], [know])

    assert "Industry Certifications" in section
    assert "Professional & Partner Badges" in section
    assert "Knowledge & Learning Badges" in section


def test_update_readme_replaces_between_markers(tmp_path, monkeypatch, capsys):
    readme = tmp_path / "README.md"
    readme.write_text(
        "# Hi\n<!-- CREDLY-BADGES:START -->\nold stuff\n<!-- CREDLY-BADGES:END -->\nfooter\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(mod, "README_PATH", str(readme))

    changed = mod.update_readme(r"new badges \g<0>")

    assert changed is True
    content = readme.read_text(encoding="utf-8")
    assert "old stuff" not in content
    # Backslash sequences must be kept literal, not treated as backreferences
    assert r"new badges \g<0>" in content
    assert content.startswith("# Hi\n")
    assert content.endswith("footer\n")


def test_update_readme_no_change(tmp_path, monkeypatch):
    readme = tmp_path / "README.md"
    readme.write_text(
        "<!-- CREDLY-BADGES:START -->\nsame\n<!-- CREDLY-BADGES:END -->",
        encoding="utf-8",
    )
    monkeypatch.setattr(mod, "README_PATH", str(readme))

    assert mod.update_readme("same") is False


def test_update_readme_missing_markers_exits(tmp_path, monkeypatch):
    readme = tmp_path / "README.md"
    readme.write_text("no markers here", encoding="utf-8")
    monkeypatch.setattr(mod, "README_PATH", str(readme))

    with pytest.raises(SystemExit):
        mod.update_readme("anything")


# ---------------------------------------------------------------- fetching


def test_fetch_badges_follows_every_page(monkeypatch):
    first = "https://www.credly.com/users/someone/badges.json"
    second = "https://www.credly.com/users/someone/badges.json?api=api&page=2"
    pages = {
        first: {"data": [make_badge("A")], "metadata": {"next_page_url": second}},
        second: {"data": [make_badge("B")], "metadata": {"next_page_url": None}},
    }
    asked = []

    def fake_fetch_url(url, accept):
        asked.append(url)
        return json.dumps(pages[url]).encode()

    monkeypatch.setattr(mod, "fetch_url", fake_fetch_url)

    data = mod.fetch_badges("someone")

    assert data == {"data": [make_badge("A"), make_badge("B")]}
    assert asked == [first, second]


def test_fetch_badges_stops_at_a_wrong_username_without_retrying(monkeypatch, capsys):
    calls = []

    def not_found(req, timeout):
        calls.append(req.full_url)
        raise urllib.error.HTTPError(req.full_url, 404, "Not Found", {}, None)

    monkeypatch.setattr(mod.urllib.request, "urlopen", not_found)
    monkeypatch.setattr(mod.time, "sleep", lambda s: pytest.fail("retried a 404"))

    with pytest.raises(SystemExit):
        mod.fetch_badges("no-such-user")

    assert calls == ["https://www.credly.com/users/no-such-user/badges.json"]
    assert "Credly user 'no-such-user' not found (404)" in capsys.readouterr().out


OTHER = "https://www.credly.com/api/v1/users/someone/external_badges/open_badges/public"


def other_record(name, image_url, badge_url, issued="2025-12-30"):
    """One record of the Other tab's API, trimmed to the fields the action reads."""
    return {
        "id": f"id-{name}",
        "public": True,
        "external_badge": {
            "badge_name": name,
            "issuer_name": "Oracle",
            "issued_at_date": issued,
            "expires_at_date": None,
            "badge_url": badge_url,
            "image_url": image_url,
            "verification_status": {"verified": False},
        },
    }


def test_fetch_other_badges_shapes_every_page_like_badges_json(monkeypatch, capsys):
    first = f"{OTHER}?page=1&page_size=48"
    second = f"{OTHER}?page=2&page_size=48"
    image = "https://images.credly.com/images/x/OCPJSE8.png"
    pages = {
        first: {
            "data": [other_record("Java Pro", image, "https://oracle.example/v?id=1")],
            "metadata": {"next_page_url": second},
        },
        second: {
            "data": [
                other_record("No link", image, "javascript:alert(1)"),
                other_record("Offsite image", "https://evil.example/x.png", ""),
            ],
            "metadata": {"next_page_url": None},
        },
    }
    asked = []

    def fake_fetch_url(url, accept):
        asked.append(url)
        return json.dumps(pages[url]).encode()

    monkeypatch.setattr(mod, "fetch_url", fake_fetch_url)

    badges = mod.fetch_other_badges("someone")

    assert asked == [first, second]
    assert badges == [
        {
            "id": "id-Java Pro",
            "issued_at_date": "2025-12-30",
            "expires_at_date": None,
            "link": "https://oracle.example/v?id=1",
            "badge_template": {"name": "Java Pro", "image_url": image},
        },
        {
            "id": "id-No link",
            "issued_at_date": "2025-12-30",
            "expires_at_date": None,
            # a non-https issuer link falls back to the profile's Other tab
            "link": "https://www.credly.com/users/someone/badges/other",
            "badge_template": {"name": "No link", "image_url": image},
        },
    ]
    assert "Skipping Other badge without a Credly image: Offsite image" in (
        capsys.readouterr().out
    )


def test_fetch_other_badges_refuses_a_next_page_outside_credly(monkeypatch):
    page = {"data": [], "metadata": {"next_page_url": "https://evil.example/p2"}}
    monkeypatch.setattr(mod, "fetch_url", lambda url, accept: json.dumps(page).encode())

    with pytest.raises(SystemExit):
        mod.fetch_other_badges("someone")


def test_badge_to_html_links_an_other_badge_to_its_issuer():
    badge = make_badge("Java Pro") | {"link": "https://oracle.example/v?id=1&a=b"}

    tag = mod.badge_to_html(badge, size=100)

    assert 'href="https://oracle.example/v?id=1&amp;a=b"' in tag
    assert "images.credly.com/size/100x100/images/" in tag


# ---------------------------------------------------------------- choosing badges

TODAY = date(2026, 10, 18)


def dated(name, issued=None, expires=None):
    badge = make_badge(name, badge_id=name)
    badge["issued_at_date"] = issued
    badge["expires_at_date"] = expires
    return badge


def names(badges):
    return [b["badge_template"]["name"] for b in badges]


def test_select_badges_defaults_keep_every_badge_in_profile_order():
    profile = [dated("B", "2024-01-01", "2020-01-01"), dated("A", "2026-01-01")]

    assert mod.select_badges(profile, False, "credly", 0, TODAY) == profile


def test_select_badges_hides_only_badges_past_their_expiry_day():
    profile = [
        dated("expired", expires="2026-10-17"),
        dated("last day", expires="2026-10-18"),
        dated("no expiry"),
        dated("bad date", expires="soon"),
    ]

    shown = mod.select_badges(profile, True, "credly", 0, TODAY)

    assert names(shown) == ["last day", "no expiry", "bad date"]


@pytest.mark.parametrize(
    ("sort", "expected"),
    [
        ("newest", ["2026", "2025 first", "2025 second", "undated"]),
        ("oldest", ["2025 first", "2025 second", "2026", "undated"]),
    ],
)
def test_select_badges_sorts_by_issue_date_with_undated_last(sort, expected):
    profile = [
        dated("undated"),
        dated("2025 first", "2025-05-05"),
        dated("2026", "2026-01-01"),
        dated("2025 second", "2025-05-05"),
    ]

    assert names(mod.select_badges(profile, False, sort, 0, TODAY)) == expected


def test_select_badges_limits_after_hiding_and_sorting():
    profile = [
        dated("old", "2020-01-01"),
        dated("expired", "2026-02-01", "2026-03-01"),
        dated("new", "2026-01-01"),
        dated("mid", "2024-01-01"),
    ]

    shown = mod.select_badges(profile, True, "newest", 2, TODAY)

    assert names(shown) == ["new", "mid"]


@pytest.mark.parametrize(
    ("setting", "value"),
    [
        ("HIDE_EXPIRED", "yes"),
        ("SORT", "name"),
        ("MAX_BADGES", "-1"),
        ("MAX_BADGES", "ten"),
    ],
)
def test_selection_settings_rejects_bad_values(monkeypatch, setting, value):
    monkeypatch.setattr(mod, setting, value)

    with pytest.raises(SystemExit):
        mod.selection_settings()


def test_selection_settings_reads_the_inputs(monkeypatch):
    monkeypatch.setattr(mod, "HIDE_EXPIRED", "true")
    monkeypatch.setattr(mod, "SORT", "oldest")
    monkeypatch.setattr(mod, "MAX_BADGES", "12")

    assert mod.selection_settings() == (True, "oldest", 12)


# ---------------------------------------------------------------- README mode is frozen

EN_DASH, EM_DASH = chr(0x2013), chr(0x2014)
MEDAL, MILITARY_MEDAL, BOOKS, VS16 = (
    chr(0x1F3C5),
    chr(0x1F396),
    chr(0x1F4DA),
    chr(0xFE0F),
)
MARKERS = "<!-- CREDLY-BADGES:START -->\n<!-- CREDLY-BADGES:END -->\n"
FROZEN_BADGES = [
    make_badge(f"AWS Certified Developer {EN_DASH} Associate", badge_id="c-1"),
    make_badge(
        'Terraform "Certified" <Pro> & Co\'s',
        badge_id="c-2",
        image_url="https://images.credly.com/images/t/blob",
    ),
    make_badge("Well-Architected Proficient", badge_id="p-1"),
    make_badge(
        f"AWS Knowledge: Cloud Essentials {EM_DASH} Training Badge", badge_id="k-1"
    ),
]
# Captured from the script before SVG mode existed (main at 92ca53e). README mode
# must not move a byte, and it keeps Credly's en and em dashes as they come.
FROZEN_SECTION = "\n".join(
    [
        f"{MEDAL} **Industry Certifications**",
        "",
        '<div align="center">',
        "",
        (
            '<a href="https://www.credly.com/badges/c-1" '
            f'title="AWS Certified Developer {EN_DASH} Associate">'
            '<img src="https://images.credly.com/size/100x100/images/x/y.png" '
            f'alt="AWS Certified Developer {EN_DASH} Associate" width="100" height="100"></a>'
        ),
        (
            '<a href="https://www.credly.com/badges/c-2" '
            'title="Terraform &quot;Certified&quot; &lt;Pro&gt; &amp; Co&#x27;s">'
            '<img src="https://images.credly.com/size/100x100/images/t/blob" '
            'alt="Terraform &quot;Certified&quot; &lt;Pro&gt; &amp; Co&#x27;s" '
            'width="100" height="100"></a>'
        ),
        "",
        "</div>",
        "",
        f"{MILITARY_MEDAL}{VS16} **Professional & Partner Badges**",
        "",
        '<div align="center">',
        "",
        (
            '<a href="https://www.credly.com/badges/p-1" title="Well-Architected Proficient">'
            '<img src="https://images.credly.com/size/100x100/images/x/y.png" '
            'alt="Well-Architected Proficient" width="100" height="100"></a>'
        ),
        "",
        "</div>",
        "",
        f"{BOOKS} **Knowledge & Learning Badges**",
        "",
        '<div align="center">',
        "",
        (
            '<a href="https://www.credly.com/badges/k-1" '
            f'title="AWS Knowledge: Cloud Essentials {EM_DASH} Training Badge">'
            '<img src="https://images.credly.com/size/100x100/images/x/y.png" '
            f'alt="AWS Knowledge: Cloud Essentials {EM_DASH} Training Badge" '
            'width="100" height="100"></a>'
        ),
        "",
        "</div>",
    ]
)


def test_generate_section_output_is_frozen():
    section = mod.generate_section(*mod.categorize_badges(FROZEN_BADGES))

    assert section == FROZEN_SECTION


# ---------------------------------------------------------------- SVG card

SVG = "{http://www.w3.org/2000/svg}"
# A real 1x1 PNG, so the Pillow path can decode it too when Pillow is installed.
TINY_PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNkYPhfDwAChwGA60e6kgAAAABJRU5ErkJggg=="
)


@pytest.fixture
def fetched(monkeypatch):
    """Serve every image fetch from memory and record the URLs asked for."""
    urls = []

    def fake_fetch_url(url, accept):
        urls.append(url)
        return TINY_PNG

    monkeypatch.setattr(mod, "fetch_url", fake_fetch_url)
    return urls


def badges(prefix, count):
    """Return count badges with distinct ids and image URLs."""
    return [
        make_badge(
            f"{prefix} {n}",
            badge_id=f"{prefix}-{n}",
            image_url=f"https://images.credly.com/images/{prefix}-{n}/image.png",
        )
        for n in range(count)
    ]


def card(groups, per_row=(6, 8)):
    """Render groups into a card and parse it, which fails on invalid XML."""
    return ET.fromstring(mod.render_svg(groups, list(per_row), "#60a5fa"))


def group_labels(root):
    return [t.text for t in root.iter(f"{SVG}text") if t.get("x") == "24"]


def badge_labels(root):
    return [t for t in root.iter(f"{SVG}text") if t.get("x") != "24"]


def rows(root):
    """Return the badge images of the card, grouped by row, top to bottom."""
    by_top = {}
    for img in root.iter(f"{SVG}image"):
        by_top.setdefault(img.get("y"), []).append(img)
    return list(by_top.values())


def test_svg_groups_two_folds_everything_after_certifications():
    cert, prof, know = make_badge("A"), make_badge("B"), make_badge("C")

    groups = mod.svg_groups([cert], [prof], [know], "two")

    assert groups == [
        ("Industry certifications", [cert]),
        ("Learning and partner badges", [prof, know]),
    ]


def test_svg_groups_three_keeps_the_readme_categories():
    cert, prof, know = make_badge("A"), make_badge("B"), make_badge("C")

    groups = mod.svg_groups([cert], [prof], [know], "three")

    assert groups == [
        ("Industry certifications", [cert]),
        ("Professional and partner badges", [prof]),
        ("Knowledge and learning badges", [know]),
    ]


@pytest.mark.parametrize(
    ("mode", "expected"),
    [
        ("two", ["1 INDUSTRY CERTIFICATIONS", "2 LEARNING AND PARTNER BADGES"]),
        (
            "three",
            [
                "1 INDUSTRY CERTIFICATIONS",
                "1 PROFESSIONAL AND PARTNER BADGES",
                "1 KNOWLEDGE AND LEARNING BADGES",
            ],
        ),
    ],
)
def test_render_svg_labels_each_group_with_its_count(fetched, mode, expected):
    groups = mod.svg_groups(badges("c", 1), badges("p", 1), badges("k", 1), mode)

    root = card(groups)

    assert group_labels(root) == expected


def test_render_svg_skips_empty_groups(fetched):
    groups = mod.svg_groups([], [], badges("k", 2), "three")

    root = card(groups)

    assert group_labels(root) == ["2 KNOWLEDGE AND LEARNING BADGES"]


def test_render_svg_wraps_rows_at_per_row(fetched):
    root = card([("Industry certifications", badges("c", 7))], per_row=(6,))

    assert [len(row) for row in rows(root)] == [6, 1]
    # the lone badge on the second row sits in the middle of the 840px card
    (lone,) = rows(root)[1]
    assert float(lone.get("x")) + float(lone.get("width")) / 2 == 420


def test_render_svg_repeats_the_last_per_row_value(fetched):
    groups = mod.svg_groups(badges("c", 1), badges("p", 1), badges("k", 3), "three")

    root = card(groups, per_row=(6, 2))

    # knowledge is the third group, so it wraps at the repeated last value, 2
    assert [len(row) for row in rows(root)] == [1, 1, 2, 1]


def test_render_svg_shrinks_badges_that_would_overlap(fetched):
    root = card([("Industry certifications", badges("c", 12))], per_row=(12,))

    (row,) = rows(root)
    xs = [float(img.get("x")) for img in row]
    width = float(row[0].get("width"))
    assert min(b - a for a, b in pairwise(xs)) > width


def test_render_svg_shrinks_a_long_word_to_its_column(fetched):
    long_word = [make_badge("Practitionerpractitioner")]

    root = card([("Industry certifications", long_word)], per_row=(12,))

    (label,) = badge_labels(root)
    assert float(label.get("font-size")) < 8.5


def test_short_badge_drops_the_word_badge():
    assert mod.short_badge("Claude Partner Badge - Claude Code") == (
        "Claude Partner Claude Code"
    )


def test_short_badge_keeps_issuer_and_training_rules():
    assert mod.short_badge("AWS Certified Developer - Associate") == (
        "Developer Associate"
    )
    assert mod.short_badge("AWS Cloud Quest - Training Badge") == "AWS Cloud Quest"


def test_render_svg_draws_plain_dashes(fetched):
    title = f"AWS Certified Developer {EN_DASH} Associate {EM_DASH} 2026"

    svg = mod.render_svg(
        [("Industry certifications", [make_badge(title)])], [6], "#fff"
    )

    assert EN_DASH not in svg
    assert EM_DASH not in svg
    assert (
        'aria-label="Credly badges: AWS Certified Developer - Associate - 2026"' in svg
    )


def test_render_svg_escapes_titles_into_valid_xml(fetched):
    title = 'AI "Expert" <Pro> & Co\'s'

    svg = mod.render_svg(
        [("Industry certifications", [make_badge(title)])], [6], "#fff"
    )

    root = ET.fromstring(svg)  # raises on anything that is not well-formed XML
    assert root.get("aria-label") == f"Credly badges: {title}"
    assert [t.text for t in badge_labels(root)] == ['AI "EXPERT" <PRO>', "& CO'S"]
    assert "<PRO>" not in svg


def test_render_svg_inlines_each_image_once(fetched):
    twins = [make_badge("A"), make_badge("B")]  # both use the default image URL

    root = card([("Industry certifications", twins)])

    hrefs = [img.get("href") for img in root.iter(f"{SVG}image")]
    assert all(href.startswith("data:image/") for href in hrefs)
    assert fetched == ["https://images.credly.com/images/x/y.png"]


def test_badge_data_uri_refuses_hosts_outside_the_credly_cdn(fetched):
    with pytest.raises(ValueError, match="refusing"):
        mod.badge_data_uri("file:///etc/passwd", 168)

    assert fetched == []


def test_badge_data_uri_inlines_the_png_unchanged_without_pillow(monkeypatch, fetched):
    monkeypatch.setitem(sys.modules, "PIL", None)  # import PIL now raises ImportError

    uri = mod.badge_data_uri("https://images.credly.com/images/x/y.png", 168)

    assert uri == f"data:image/png;base64,{base64.b64encode(TINY_PNG).decode()}"


@pytest.fixture
def pil():
    """Pillow's Image module; the test is skipped where Pillow is not installed."""
    return pytest.importorskip("PIL.Image")


def badge_png(pil):
    """Return a 600px PNG badge like Credly's: opaque middle, transparent corners."""
    img = pil.new("RGBA", (600, 600), (0, 0, 0, 0))
    img.paste((37, 99, 235, 255), (100, 100, 500, 500))
    out = io.BytesIO()
    img.save(out, format="PNG")
    return out.getvalue()


def test_badge_data_uri_inlines_webp_with_pillow(monkeypatch, pil):
    monkeypatch.setattr(mod, "fetch_url", lambda url, accept: badge_png(pil))

    uri = mod.badge_data_uri("https://images.credly.com/images/x/y.png", 168)

    assert uri.startswith("data:image/webp;base64,")


def test_downscale_shrinks_to_the_size_asked_as_webp(pil):
    shrunk = mod.downscale(badge_png(pil), 168)

    with pil.open(io.BytesIO(shrunk)) as img:
        assert (img.format, img.size) == ("WEBP", (168, 168))


def test_downscale_keeps_transparent_corners(pil):
    shrunk = mod.downscale(badge_png(pil), 168)

    with pil.open(io.BytesIO(shrunk)) as img:
        alpha = img.convert("RGBA").getchannel("A")
    assert (alpha.getpixel((0, 0)), alpha.getpixel((84, 84))) == (0, 255)


def test_downscale_writes_the_same_bytes_every_time(pil):
    # the scheduled workflow commits on git diff, so a quiet day must change nothing
    source = badge_png(pil)
    first = mod.downscale(source, 168)

    second = mod.downscale(source, 168)

    assert second == first


def test_downscale_falls_back_to_png_without_webp_support(monkeypatch, pil):
    features = pytest.importorskip("PIL.features")
    monkeypatch.setattr(features, "check", lambda feature: False)

    shrunk = mod.downscale(badge_png(pil), 168)

    with pil.open(io.BytesIO(shrunk)) as img:
        assert (img.format, img.size) == ("PNG", (168, 168))


def test_render_svg_mobile_layout_is_340px_wide_with_three_and_four_per_row(fetched):
    groups = mod.svg_groups(badges("c", 4), badges("p", 5), [], "two")

    root = ET.fromstring(
        mod.render_svg(groups, mod.MOBILE_PER_ROW, "#60a5fa", mod.MOBILE)
    )

    assert (root.get("width"), root.get("viewBox").split()[2]) == ("340", "340")
    assert [len(row) for row in rows(root)] == [3, 1, 4, 1]
    # labels are drawn larger than the 840px card's 8.5px
    assert float(badge_labels(root)[0].get("font-size")) == 11


def test_render_svg_cards_share_images_drawn_at_the_same_size(fetched):
    groups = mod.svg_groups(badges("c", 2), badges("p", 2), [], "two")
    images = {}

    mod.render_svg(groups, [6, 8], "#fff", mod.DESKTOP, images)
    mod.render_svg(groups, mod.MOBILE_PER_ROW, "#fff", mod.MOBILE, images)

    # the phone card draws the default desktop sizes, so nothing is fetched twice
    assert len(fetched) == 4


def test_svg_settings_rejects_a_mobile_path_equal_to_svg_path(monkeypatch):
    monkeypatch.setattr(mod, "SVG_GROUPS", "two")
    monkeypatch.setattr(mod, "SVG_PATH", "assets/card.svg")
    monkeypatch.setattr(mod, "SVG_MOBILE_PATH", "assets/./card.svg")

    with pytest.raises(SystemExit):
        mod.svg_settings()


@pytest.mark.parametrize(
    ("setting", "value"),
    [
        ("SVG_GROUPS", "four"),
        ("SVG_PER_ROW", "6,x"),
        ("SVG_PER_ROW", "0"),
        ("SVG_PER_ROW", "13"),
        ("ACCENT", "blue"),
        ("ACCENT", '#fff" onload="x'),
        ("SVG_PATH", " "),
    ],
)
def test_svg_settings_rejects_bad_values(monkeypatch, setting, value):
    monkeypatch.setattr(mod, setting, value)

    with pytest.raises(SystemExit):
        mod.svg_settings()


def test_svg_settings_accepts_a_bare_hex_accent(monkeypatch):
    monkeypatch.setattr(mod, "SVG_GROUPS", "two")
    monkeypatch.setattr(mod, "SVG_PER_ROW", "6, 8")
    monkeypatch.setattr(mod, "ACCENT", "60A5FA")

    assert mod.svg_settings() == ([6, 8], "#60a5fa")


# ---------------------------------------------------------------- main()


def stub_profile(tmp_path, monkeypatch, output):
    """Point main() at scratch files and a stubbed Credly profile."""
    readme = tmp_path / "README.md"
    readme.write_text(MARKERS, encoding="utf-8")
    svg = tmp_path / "assets" / "credly-badges.svg"
    outputs = tmp_path / "github-output"
    monkeypatch.setattr(mod, "fetch_badges", lambda username: {"data": FROZEN_BADGES})
    # include-other is off by default, so the Other tab is never fetched
    monkeypatch.setattr(
        mod, "fetch_other_badges", lambda username: pytest.fail("fetched Other")
    )
    settings = {
        "CREDLY_USERNAME": "someone",
        "OUTPUT": output,
        "README_PATH": str(readme),
        "SVG_PATH": str(svg),
        "SVG_GROUPS": "two",
        "SVG_PER_ROW": "6,8",
        "ACCENT": "#60a5fa",
        "SVG_MOBILE_PATH": "",
        "HIDE_EXPIRED": "false",
        "SORT": "credly",
        "MAX_BADGES": "0",
        "INCLUDE_OTHER": "false",
        "COMMIT": "false",
        "GITHUB_OUTPUT": str(outputs),
    }
    for name, value in settings.items():
        monkeypatch.setattr(mod, name, value)
    return readme, svg, outputs


def test_main_readme_mode_writes_only_the_readme(tmp_path, monkeypatch, fetched):
    readme, svg, outputs = stub_profile(tmp_path, monkeypatch, "readme")

    mod.main()

    assert readme.read_text(encoding="utf-8") == (
        f"<!-- CREDLY-BADGES:START -->\n{FROZEN_SECTION}\n<!-- CREDLY-BADGES:END -->\n"
    )
    assert not svg.exists()
    assert fetched == []  # README mode never downloads an image
    assert outputs.read_text(encoding="utf-8") == (
        "total-badges=4\ncertifications-count=2\nprofessional-count=1\n"
        "knowledge-count=1\nchanged=true\n"
    )


def test_main_svg_mode_writes_the_card_and_leaves_the_readme(
    tmp_path, monkeypatch, fetched
):
    readme, svg, outputs = stub_profile(tmp_path, monkeypatch, "svg")

    mod.main()

    assert readme.read_text(encoding="utf-8") == MARKERS
    assert ET.parse(svg).getroot().tag == f"{SVG}svg"
    assert outputs.read_text(encoding="utf-8").endswith("changed=true\n")


def test_main_svg_mode_reports_no_change_on_a_rerun(tmp_path, monkeypatch, fetched):
    _, svg, outputs = stub_profile(tmp_path, monkeypatch, "svg")
    mod.main()
    first = svg.read_bytes()

    mod.main()

    assert svg.read_bytes() == first
    assert outputs.read_text(encoding="utf-8").endswith("changed=false\n")


def test_main_rejects_an_unknown_output_before_fetching(tmp_path, monkeypatch):
    stub_profile(tmp_path, monkeypatch, "pdf")
    monkeypatch.setattr(mod, "fetch_badges", lambda username: pytest.fail("fetched"))

    with pytest.raises(SystemExit):
        mod.main()


def test_main_writes_the_phone_card_next_to_the_desktop_card(
    tmp_path, monkeypatch, fetched
):
    _, svg, outputs = stub_profile(tmp_path, monkeypatch, "svg")
    mobile = tmp_path / "assets" / "credly-badges-mobile.svg"
    monkeypatch.setattr(mod, "SVG_MOBILE_PATH", str(mobile))

    mod.main()

    assert ET.parse(svg).getroot().get("width") == "840"
    assert ET.parse(mobile).getroot().get("width") == "340"
    # the fetches the 840px card makes on its own (two URLs, one of them at two
    # sizes); the phone card draws the same sizes and adds none
    assert len(fetched) == 3
    assert outputs.read_text(encoding="utf-8").endswith("changed=true\n")


def test_main_readme_mode_ignores_the_phone_card(tmp_path, monkeypatch, fetched):
    stub_profile(tmp_path, monkeypatch, "readme")
    mobile = tmp_path / "credly-badges-mobile.svg"
    monkeypatch.setattr(mod, "SVG_MOBILE_PATH", str(mobile))

    mod.main()

    assert not mobile.exists()
    assert fetched == []


def test_main_counts_only_the_badges_shown(tmp_path, monkeypatch, fetched):
    _, _, outputs = stub_profile(tmp_path, monkeypatch, "readme")
    monkeypatch.setattr(mod, "MAX_BADGES", "3")

    mod.main()

    assert outputs.read_text(encoding="utf-8").startswith(
        "total-badges=3\ncertifications-count=2\nprofessional-count=1\n"
        "knowledge-count=0\n"
    )


def test_main_include_other_adds_the_other_tab_after_credly_badges(
    tmp_path, monkeypatch, fetched
):
    readme, _, outputs = stub_profile(tmp_path, monkeypatch, "readme")
    other = make_badge("Oracle Certified Java Pro") | {
        "link": "https://oracle.example/v"
    }
    monkeypatch.setattr(mod, "fetch_other_badges", lambda username: [other])
    monkeypatch.setattr(mod, "INCLUDE_OTHER", "true")

    mod.main()

    section = readme.read_text(encoding="utf-8")
    assert (
        'href="https://oracle.example/v" title="Oracle Certified Java Pro"' in section
    )
    # the keyword categories apply to Other badges too: "Certified" is a certification
    assert outputs.read_text(encoding="utf-8").startswith(
        "total-badges=5\ncertifications-count=3\n"
    )


@pytest.mark.parametrize(
    ("setting", "value"),
    [
        ("COMMIT", "yes"),
        ("SORT", "random"),
        ("MAX_BADGES", "1.5"),
        ("INCLUDE_OTHER", "yes"),
    ],
)
def test_main_rejects_bad_inputs_before_fetching(tmp_path, monkeypatch, setting, value):
    stub_profile(tmp_path, monkeypatch, "readme")
    monkeypatch.setattr(mod, setting, value)
    monkeypatch.setattr(mod, "fetch_badges", lambda username: pytest.fail("fetched"))

    with pytest.raises(SystemExit):
        mod.main()


# ---------------------------------------------------------------- style: flat

# sha256 of the classic cards main() writes for FROZEN_BADGES with Pillow hidden,
# captured from origin/main at d2b3cb1 (v1.5.0): the default style must not move a byte
CLASSIC_SHA256 = {
    "credly-badges.svg": "0765e76bb3316552adcfd6866800c68d591dcb7bbc65edb37aaa5fcd5f7fd399",
    "credly-badges-mobile.svg": "e890bcc8802ff65dd9f3800bf86bf3d4416051b72d1d1b8571e9fecb172fe227",
}
LOOP_SECONDS = {"2s", "3s", "4s", "6s", "12s", "24s"}
ANIMATIONS = (f"{SVG}animate", f"{SVG}animateTransform")


@pytest.fixture
def plain(monkeypatch, fetched):
    """Images served from memory with Pillow hidden, so every data URI has one length."""
    monkeypatch.setitem(sys.modules, "PIL", None)
    return fetched


def image_length():
    return len(mod.badge_data_uri("https://images.credly.com/images/x/y.png", 64))


def flat_cards(groups, per_row=(6, 8)):
    """Render both flat cards from one image cache; return (desktop root, phone root, markup)."""
    images = {}
    desktop = mod.render_flat(groups, list(per_row), "#60a5fa", images)
    phone = mod.render_flat_phone(groups, "#60a5fa", images)
    return ET.fromstring(desktop), ET.fromstring(phone), desktop + phone


def mixed():
    return mod.svg_groups(badges("c", 7), badges("p", 5), badges("k", 9), "two")


def texts(root):
    """Return the mono micro-labels: the count line, group headings and +N more lines."""
    return [t.text for t in root.iter(f"{SVG}text") if t.get("class") == "m"]


def test_flat_cards_are_840_and_320_wide(plain):
    desktop, phone, _ = flat_cards(mixed())

    assert (desktop.get("width"), desktop.get("viewBox").split()[2]) == ("840", "840")
    assert (phone.get("width"), phone.get("viewBox").split()[2]) == ("320", "320")


def test_flat_cards_rest_on_their_finished_frame(plain):
    # a still render (no SMIL) draws the element's own attributes: nothing may start hidden
    for root in flat_cards(mixed())[:2]:
        for element in root.iter():
            assert element.get("opacity") != "0"
            assert element.get("begin") is None
        entrances = [a for a in root.iter() if a.tag in ANIMATIONS and a.get("fill")]
        assert entrances
        for animation in entrances:
            first, held, _ = animation.get("values").split(";")
            # the start value holds from 0 s until the block's turn, then it eases in
            assert first == held
            assert animation.get("keyTimes").startswith("0;")
            assert animation.get("fill") == "freeze"


def test_flat_loops_run_on_the_page_clock(plain):
    groups = mod.svg_groups(badges("c", 20), badges("p", 3), [], "two")

    for root in flat_cards(groups, per_row=(12, 8))[:2]:
        loops = [a for a in root.iter() if a.get("repeatCount") == "indefinite"]
        assert loops
        for animation in loops:
            assert animation.get("dur") in LOOP_SECONDS
            times = [float(t) for t in animation.get("keyTimes").split(";")]
            assert times[0] == 0
            assert times[-1] == 1
            assert times == sorted(times)


def test_flat_text_never_drops_below_the_floor(plain):
    long_name = make_badge("Practitionerpractitionerpractitioner Associate " * 3)
    groups = mod.svg_groups([long_name, *badges("c", 2)], badges("p", 4), [], "two")

    desktop, phone, _ = flat_cards(groups, per_row=(12, 12))

    assert min(float(t.get("font-size")) for t in desktop.iter(f"{SVG}text")) >= 10.5
    assert min(float(t.get("font-size")) for t in phone.iter(f"{SVG}text")) >= 11.5


def test_flat_cards_have_no_gradient_glow_or_sheen(plain):
    _, _, markup = flat_cards(mixed())

    for banned in ("Gradient", "<filter", "skewX", "shine", "@keyframes", "animation:"):
        assert banned not in markup


def test_flat_cards_count_every_badge_and_agree(plain):
    desktop, phone, _ = flat_cards(mixed())

    for root in (desktop, phone):
        assert texts(root)[:3] == [
            "21 CREDLY BADGES",
            "7 INDUSTRY CERTIFICATIONS",
            "14 LEARNING AND PARTNER BADGES",
        ]
        assert root.get("aria-label").startswith("21 Credly badges: c 0, c 1")


def test_flat_budget_keeps_certifications_first_in_whole_rows(plain, monkeypatch):
    # room for eight images: eight certifications fit, cut back to two whole rows of three
    monkeypatch.setattr(mod, "IMAGE_BUDGET", image_length() * 8)
    groups = mod.svg_groups(badges("c", 10), badges("p", 9), [], "two")

    desktop = ET.fromstring(mod.render_flat(groups, [3, 4], "#60a5fa"))

    assert [len(row) for row in rows(desktop)] == [3, 3, 2]
    # the two learning badges left fit no whole row of four, so the two that fit stay
    assert "+4 MORE ON CREDLY" in texts(desktop)
    assert "+7 MORE ON CREDLY" in texts(desktop)


def test_flat_budget_cuts_later_groups_to_whole_rows(plain, monkeypatch):
    monkeypatch.setattr(mod, "IMAGE_BUDGET", image_length() * 15)
    groups = mod.svg_groups(badges("c", 10), badges("p", 9), [], "two")

    desktop, phone, _ = flat_cards(groups, per_row=(3, 4))

    # every certification fits; five learning badges fit, cut back to one row of four
    assert [len(row) for row in rows(desktop)] == [3, 3, 3, 1, 4]
    assert [t for t in texts(desktop) if "MORE" in t] == ["+5 MORE ON CREDLY"]
    # the phone card shows one row of five under its certifications
    assert [len(row) for row in rows(phone)] == [3, 3, 3, 1, 5]
    assert [t for t in texts(phone) if "MORE" in t] == ["+4 MORE ON CREDLY"]


def test_flat_lit_border_walks_the_first_groups_tiles(plain):
    desktop, phone, _ = flat_cards(mixed())

    for root in (desktop, phone):
        (lit,) = [r for r in root.iter(f"{SVG}rect") if r.get("stroke-width") == "1.5"]
        (walk,) = lit.iter(f"{SVG}animateTransform")
        assert walk.get("values").startswith("0 0;")
        assert walk.get("dur") == "12s"


def test_main_writes_flat_cards_that_share_every_image(tmp_path, monkeypatch, plain):
    _, svg, outputs = stub_profile(tmp_path, monkeypatch, "svg")
    mobile = tmp_path / "assets" / "credly-badges-mobile.svg"
    monkeypatch.setattr(mod, "SVG_MOBILE_PATH", str(mobile))
    monkeypatch.setattr(mod, "STYLE", "flat")

    mod.main()

    assert ET.parse(svg).getroot().get("width") == "840"
    assert ET.parse(mobile).getroot().get("width") == "320"
    # two certification images and one other, fetched once for both cards
    assert len(plain) == 3
    assert outputs.read_text(encoding="utf-8").endswith("changed=true\n")


@pytest.mark.parametrize("style", [None, "classic"])
def test_main_classic_style_is_byte_identical_to_v1_5_0(
    tmp_path, monkeypatch, plain, style
):
    _, svg, _ = stub_profile(tmp_path, monkeypatch, "svg")
    mobile = svg.with_name("credly-badges-mobile.svg")
    monkeypatch.setattr(mod, "SVG_MOBILE_PATH", str(mobile))
    if style:
        monkeypatch.setattr(mod, "STYLE", style)

    mod.main()

    for path in (svg, mobile):
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        assert digest == CLASSIC_SHA256[path.name]


def test_main_rejects_an_unknown_style_before_fetching(tmp_path, monkeypatch):
    stub_profile(tmp_path, monkeypatch, "svg")
    monkeypatch.setattr(mod, "STYLE", "glass")
    monkeypatch.setattr(mod, "fetch_badges", lambda username: pytest.fail("fetched"))

    with pytest.raises(SystemExit):
        mod.main()


def test_main_readme_mode_ignores_style(tmp_path, monkeypatch, fetched):
    readme, _, _ = stub_profile(tmp_path, monkeypatch, "readme")
    monkeypatch.setattr(mod, "STYLE", "flat")

    mod.main()

    assert FROZEN_SECTION in readme.read_text(encoding="utf-8")
    assert fetched == []


# ---------------------------------------------------------------- commit: true


def run_git(cwd, *args):
    return subprocess.run(
        ["git", *args], cwd=cwd, check=True, capture_output=True, text=True
    ).stdout


@pytest.fixture
def clone(tmp_path, monkeypatch):
    """A clone of a local bare remote, holding a README with the markers."""
    remote, seed, work = tmp_path / "remote.git", tmp_path / "seed", tmp_path / "work"
    run_git(tmp_path, "init", "--quiet", "--bare", str(remote))
    run_git(tmp_path, "init", "--quiet", str(seed))
    (seed / "README.md").write_text(MARKERS, encoding="utf-8")
    run_git(seed, "add", "README.md")
    run_git(seed, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "init")
    run_git(seed, "push", "--quiet", str(remote), "HEAD")
    run_git(tmp_path, "clone", "--quiet", str(remote), str(work))
    monkeypatch.chdir(work)
    return remote, work


def remote_log(remote):
    return run_git(remote, "log", "--format=%an <%ae>|%s", "--name-only")


def remote_head(remote):
    """Return the newest commit's author|subject line, then the files it touched."""
    out = run_git(remote, "log", "-1", "--format=%an <%ae>|%s", "--name-only")
    return [line for line in out.splitlines() if line]


def test_main_commits_and_pushes_only_the_written_files(clone, monkeypatch, fetched):
    remote, work = clone
    stub_profile(work, monkeypatch, "both")
    for name, value in {
        "README_PATH": "README.md",
        "SVG_PATH": "assets/credly-badges.svg",
        "SVG_MOBILE_PATH": "assets/credly-badges-mobile.svg",
        "GITHUB_OUTPUT": "",
        "COMMIT": "true",
        "COMMIT_MESSAGE": "chore: sync badges",
    }.items():
        monkeypatch.setattr(mod, name, value)
    (work / "unrelated.txt").write_text("not mine", encoding="utf-8")

    mod.main()

    head = remote_head(remote)
    assert head[0] == f"{mod.BOT_NAME} <{mod.BOT_EMAIL}>|chore: sync badges"
    assert sorted(head[1:]) == [
        "README.md",
        "assets/credly-badges-mobile.svg",
        "assets/credly-badges.svg",
    ]
    assert "unrelated.txt" not in remote_log(remote)


def test_main_does_not_commit_when_nothing_changed(clone, monkeypatch, fetched):
    remote, work = clone
    stub_profile(work, monkeypatch, "readme")
    monkeypatch.setattr(mod, "README_PATH", "README.md")
    monkeypatch.setattr(mod, "GITHUB_OUTPUT", "")
    monkeypatch.setattr(mod, "COMMIT", "true")
    mod.main()
    before = remote_log(remote)

    mod.main()

    assert remote_log(remote) == before


def test_commit_and_push_reports_a_push_it_cannot_make(clone, capsys):
    remote, work = clone
    (work / "README.md").write_text("changed", encoding="utf-8")
    run_git(work, "remote", "set-url", "origin", str(remote.parent / "missing.git"))

    with pytest.raises(SystemExit):
        mod.commit_and_push(["README.md"], "chore: update Credly badges")

    assert "git push failed" in capsys.readouterr().out
