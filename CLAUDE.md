# CLAUDE.md

> Stacks on the workspace root `CLAUDE.md`, which loads by itself. Only what the code does not show.

Composite GitHub Action that syncs Credly badges into a profile README between `<!-- CREDLY-BADGES:START/END -->` markers, draws them as an SVG card, or both (`output`). Public, and run on a schedule by other people's workflows through `@v1`.

## Run and check

```
uv run --with ruff==0.17.1 ruff check .
uv run --with pytest python -m pytest -v
uv run --with pytest --with pillow==13.0.0 python -m pytest -v
```

- The Pillow tests skip where Pillow is missing, which includes CI's `test` job. Run the third line before touching `downscale()`.
- By hand: `CREDLY_USERNAME=<u> python update-credly-badges.py` against a README with the markers (`README_PATH`). SVG mode needs no README: `CREDLY_USERNAME=<u> OUTPUT=svg SVG_PATH=card.svg uv run --no-project --with pillow==13.0.0 python update-credly-badges.py`.
- CI's `action` job is the only one that loads `action.yml`, and the only check of the Pillow install and the live image fetch. Nothing in CI runs `commit: true`; the tests cover it against a bare remote.

## Release

- `v1` is a moving major tag: tag `v1.x.y` on the merge commit, then `git tag -f v1`, `git push -f origin v1`, and add the CHANGELOG entry.
- Moving `v1` does not reach Sagar's own profile: `Sagargupta16/Sagargupta16/.github/workflows/update-credly-badges.yml` pins a full commit SHA with a `# vX.Y.Z` comment. Re-pin it too.
- Moving `v1` does reach other people. On 2026-12-29 a code search showed seven public workflows on `@v1`, five in README mode and two in SVG mode, committing what the run changes. So any change to README-mode bytes, the default card or the Pillow version lands as a commit in their repos. Find them with `gh search code "Sagargupta16/credly-badge-readme-action@v1"`.
- `FROZEN_SECTION` (README mode) and `CLASSIC_SHA256` (default cards) in the tests guard those bytes. A failure means every consumer's output changes, not that the expected value needs updating.

## Not visible in the code

- `action.yml` pins Pillow inside a `run:` block, and `ci.yml` pins ruff and pytest the same way. Renovate does not read versions there: bump by hand. The pins keep a tool release from turning an unchanged tree red.
- A Pillow bump is not byte-stable even with the same libwebp, so it is one card commit for each SVG consumer.
- There is no `ruff.toml` on purpose: the tree passes ruff's full default set, and narrowing it once hid a real finding (`EXE001`; the script is mode 100755 in git).
- `examples/*.svg` are renders of Sagar's public profile; re-render them after a card change (`SVG_MOBILE_PATH` for the phone pair, `STYLE=flat` for the flat pair). `scripts/phone-preview.py` (Playwright, network) re-measures the phone numbers the README quotes.
- `docs/diagrams/how-it-works-*.svg` come from `how-it-works.yaml` through orrery (command in its header). Every node carries `evidence:`, so `orrery verify` names the nodes to update when the script, `action.yml` or the README workflows move.

## Gotchas

- A new input touches three places: `action.yml` inputs, its env block, and the env read in the script. A new output needs a `value:` mapping and the step `id:`, or it resolves to an empty string.
- The Pillow install stays a YAML block scalar (`run: |`): a bare `:all:` in a plain scalar parses as a mapping.
- Badge names and URLs are untrusted API data: keep `html.escape()`, the `images.credly.com` check in `badge_data_uri` (urllib would also open a `file://` URL) and the prefix check on `next_page_url`.
- `update_readme` uses `re.subn` with a lambda so backslashes in badge text stay literal.
- The data source is Credly's undocumented public `users/<name>/badges.json`, 48 badges a page. It leaves out the profile's Other tab, which `include-other` reads from a second endpoint and reshapes, with a `link` key.
- The CDN serves a resized `size/NxN` image only for some sizes, so the card fetches the original and shrinks it with Pillow.
- SVG output must stay deterministic: consumers detect change with `git diff`.
- `label[:lines]` drops a label's extra lines without a warning, so check a font or column change against the example badges for lost words.
- The phone card's badge sizes match the wide card's defaults so that the second render reuses the fetched images. The flat cards share one image budget (`IMAGE_BUDGET`).

## Rules here

- README mode stays stdlib only. The one third-party import is Pillow, inside `downscale()` behind `except ImportError`; any other one breaks every consumer.
