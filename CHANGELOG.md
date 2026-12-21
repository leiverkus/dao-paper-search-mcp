# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

## [1.3.0] - 2026-12-21

PropylaeumDOK, IAA Publications and single OpenEdition journals are now searched
completely, from a local index that the first search builds. **Negative findings from
`search_propylaeum`, `search_iaa` or `search_openedition` obtained with 1.2.1 or earlier
should be repeated:** without a year only 300 records were read, and `search_iaa` looked
only in ʿAtiqot unless another series was named. Tool names and response schemas are
unchanged; `collection` of `search_iaa` now defaults to all series.

### Added

- **`search_propylaeum` and `search_iaa` search their whole catalogue**, and
  `search_openedition` whole journals. The servers cannot search, and reading all records
  takes longer than a tool call may last. The records are now read once into a local index
  (SQLite, in the user's cache directory; `DAO_PAPER_SEARCH_CACHE_DIR` sets another one)
  and updated once a day. Works from 2013 to 2023 in PropylaeumDOK, so far mostly out of
  reach, are found.
- `search_openedition` accepts several journals, e.g. `"journals:syria,journals:rhr"`.
- `search_iaa` knows the collections `"iaa-reports"` and `"qadum"`.

### Changed

- **The first search of a catalogue takes longer.** After 40 seconds the tools report an
  error with the progress and the time to wait. The harvest goes on in the background, and
  is resumed if the server is stopped in between.
- **`search_iaa` searches all series by default**, no longer only ʿAtiqot, which was the
  default because the others took too long.
- Results from the index are sorted by year, newest first, no longer by date of upload.
- If there are more matches than `max_results`, `verification_note` says how many. Until now
  nothing showed that a list was cut. An index search leaves out the oldest papers.
- If the daily update fails, results come from the older index and give its date in
  `verification_note`. If nothing matches in it, that is an error.

### Fixed

- **Searches without a year returned `[]` although only 300 records had been read.**
  `search_openedition` now reports an error in that case, and results from a part of a set
  say in `verification_note` how much was searched.
- `search_iaa` takes the year of *Qadum* articles from the portal's volume list. Some
  articles of volume 1 (2025) carry a date in 2024.
- A mistyped `collection` is reported as an error instead of `[]`. An existing set without
  records is not an error.
- The docstring of `search_openedition` named *Semitica* and *Topoi*, which its server
  does not have.
- **A maintenance page sent with HTTP 200 passed for an empty result or the end of the
  list** in `search_openedition`, `search_propylaeum`, `search_iaa` and `search_arxiv`. It is
  now an error. If a server sends fewer records than it announced, that is an error or is
  said in `verification_note`.
- The 40 seconds for reading part of an OpenEdition set are now a limit. A request that was
  already running could exceed them by up to 30 seconds.
- **DOIs with characters such as `#`, `?` or `<` gave broken links**, in citations and in
  `landing_page_url`. They are now percent-encoded there. In the other direction, a DOI taken
  from a URL is decoded, and the URL's query and fragment are left out, so that
  `search_crossref` finds `https://doi.org/10.…/…%23…?utm_source=…`. `search_zenon` no
  longer cuts off a closing bracket that belongs to the DOI.

## [1.2.1] - 2026-12-21

Patch release: several tools returned `[]`, or records from the wrong years, where the
real result was hits or an error. **Negative findings from `search_ixtheo` and
`search_biorxiv`, from `search_gnomon` with a year filter, and any year-filtered result
from `search_iaa`, `search_propylaeum` or `search_openedition` obtained with 1.2.0 or
earlier should be repeated.** Tool names, arguments and response schemas are unchanged.

### Fixed

- **`search_ixtheo` always returned `[]`.** It sent `title all "…"`, which the BSZ
  server refuses. It now searches the title keyword index (`pica.tit`). The docstring
  no longer promises a full-text search, which never took place.
- **`search_gnomon` returned `[]` whenever a year was given; `search_ixtheo` had the
  same defect.** Neither server accepts `<=` or `>=`. Year ranges are now applied
  server-side through `pica.jhr`. Records without a publication year are left out
  when a year filter is set.
- **Refused SRU queries were reported as "no hits".** Both adapters now raise an error
  with the diagnostic code, its message and the CQL. Zero hits still returns `[]`.
- **`search_ixtheo` and `search_gnomon` never read past the first 20 records.** The
  servers do not send `nextRecordPosition`, on which paging relied. The next page is
  now derived from the hit count, up to the existing cap of 60 records.
- **Matching records were dropped by the client-side word filter.** It did not see
  subtitles and compared spelling literally. It now covers all title, person, series,
  subject and abstract fields and ignores diacritics, punctuation and `ß`/`ss`. For
  "Landverheissung", 54 of 64 server hits are kept instead of 9.
- **Error messages did not reach the client.** Since the move to `mcp` 2.x (1.1.0) the
  SDK replaces the text of every exception other than `ToolError` with "Error
  executing tool …", which hid the `CORE_API_KEY` hint, among others. All tools now
  report missing configuration, refused queries, HTTP errors, timeouts and unreadable
  answers in plain text. Unexpected exceptions stay generic.
- **Other services' errors were reported as "no hits".** OAI-PMH errors
  (`search_iaa`, `search_propylaeum`, `search_openedition`) and Europe PMC errors
  (`search_biorxiv`) are now raised. `resolve_author` says so when Wikidata or GND
  could not be queried, instead of "No match".
- **`search_biorxiv` always returned `[]`.** It looked for the server name in
  `journalTitle`, which Europe PMC does not send for preprints. The query is now
  restricted to bioRxiv and medRxiv on the server (`PUBLISHER:`), and the name is read
  from `bookOrReportDetails.publisher`.
- **`search_arxiv` failed on every call.** The API answers plain `http` with a redirect
  that was not followed. The adapter now uses `https`.
- **`year_from`/`year_to` did not filter by publication year** in `search_propylaeum`,
  `search_openedition` and `search_iaa`. They were sent as OAI-PMH `from`/`until`, which
  compare the date a record was last changed. The publication year is now checked on each
  record; records without a year are left out when a year is given. `from` is still sent to
  skip older records, `until` no longer is, because it hid old papers with a recent change.
- **`search_iaa` reported wrong years for ʿAtiqot and Cornerstone.** The portal gives the
  day of upload as the date; only 217 of 1437 ʿAtiqot records carried the right year. The
  year now comes from the portal's volume list.

### Changed

- With a year, `search_propylaeum`, `search_openedition` and `search_iaa` read records for
  up to 40 seconds instead of three pages. If that is not enough to find a match, they
  report an error instead of `[]`. The docstrings state how much of each catalogue a
  search can reach.

### Added

- Live tests for the SRU queries (`tests/test_sru_live.py`) and for the faults above
  (`tests/test_adapters_live.py`), deselected in CI.

## [1.2.0] - 2026-10-27

Minor release: `search_crossref` looks a DOI up directly. Tool names and
arguments are unchanged; a DOI query now returns the work it names, or nothing.

### Added

- **`search_crossref` looks a DOI up instead of searching for it.** A query that is
  one DOI — bare, `doi:…`, or a `doi.org` URL, in any case — goes to
  `GET /works/{doi}` and returns exactly that record. A DOI Crossref does not know
  returns an empty list. There is deliberately no fallback to a search: for a DOI,
  a fuzzy match is wrong metadata presented as verified.

### Fixed

- **A DOI passed to `search_crossref` returned a different work.** The tool's
  docstring promised verification "by DOI", but the DOI went through
  `query.bibliographic` like any free text. For
  `10.1179/tav.1996.1996.2.170` (Finkelstein 1996, *Tel Aviv*) the first of three
  hits was an unrelated 2024 article, with or without the `https://doi.org/` prefix.
  Clients verifying a citation by DOI got that article's `inline_citation` and
  `authoritative_bibliography_line`. Detection is stricter than `normalize_doi`, so
  free text that merely starts with `10.` ("10. Jahrhundert …") is still searched.

## [1.1.0] - 2026-10-27

Minor release: the SDK dependency changes major (`mcp` 1.x → 2.x). Tool names,
arguments and responses are unchanged.

### Changed

- **Migrated to the `mcp` 2.x SDK.** The server is built on
  `mcp.server.mcpserver.MCPServer`, which replaced `FastMCP` in `mcp` 2.0; the
  dependency moves from `mcp>=1.12,<2` to `mcp>=2.3,<3`. This lifts the stopgap
  bound from 1.0.1. The upper bound stays, one major ahead, so the next breaking
  SDK release cannot reach a fresh `uvx` install unannounced, as 2.0 did.

  No tool changes. `tools/list` was recorded under `mcp` 1.27.1 before the
  migration and compared after it: all 17 tools, with descriptions and input and
  output schemas, are identical, and a live `search_crossref` call returns
  identical structured content, `inline_citation` and `audit` included.

### Fixed

- **`serverInfo.version` reports this package's version.** Under 1.x it carried the
  SDK's own version (e.g. `1.27.1`), and 2.x would have sent an empty string. It now
  comes from the installed package metadata, as does `__version__`, which had stayed
  at `0.1.0` since the first commit.

### Added

- `tests/test_server.py` pins the registered tool names, so an SDK change that
  drops a tool fails the build instead of a client's call.

## [1.0.1] - 2026-08-05

Hotfix release. No API or behaviour changes.

### Fixed

- Constrain the `mcp` dependency to `>=1.12,<2`. The `mcp` 2.0.0 release
  removed `mcp.server.fastmcp` (superseded by `mcp.server.mcpserver`),
  so the previously unbounded `mcp>=1.12` requirement resolved to 2.0.0
  on fresh `uvx` installs and the server aborted at import with
  `ModuleNotFoundError: No module named 'mcp.server.fastmcp'`. Existing
  installs with a cached `mcp` 1.x environment were unaffected, which is
  why the failure appeared without any change to this codebase.

  Migrating `server.py` to the `mcp` 2.x API is tracked separately; the
  upper bound is a stopgap and should be lifted once that lands.

## [1.0.0] - 2026-05-24

First PyPI release and 1.0 API stability commitment. QA infrastructure
parity with `leiverkus/open-document-skills`.

The `DAOPaper` output schema (inline-citation block, `audit`,
`identifiers`) and the eleven search/resolve tool names are now
considered stable and will follow semver. Additions remain non-breaking;
removals or renames trigger a major bump.

### Added

- GitHub Actions `tests.yml` workflow — four jobs (lint via ruff, smoke
  on Py 3.11/3.12/3.13, mypy typecheck, coverage with `--cov-fail-under=40`)
  on every push and pull request. CI runs `pytest -m "not live"` so the
  live verification suite never hits real upstreams in CI.
- GitHub Actions `publish.yml` workflow — publishes to PyPI on every
  GitHub Release via Trusted Publishing (OIDC, no token in the repo).
- `dev` extras in `pyproject.toml` adding ruff, mypy, pytest-cov, build,
  pre-commit on top of the existing `test` deps.
- Tool configs in `pyproject.toml`: `[tool.ruff]`, `[tool.mypy]`,
  `[tool.coverage.*]`.
- `.pre-commit-config.yaml` running `ruff-check --fix` + `ruff-format`.
- `CONTRIBUTING.md` documenting the local QA loop and release flow.
- README badges (Tests, PyPI, Python, License) under the H1.

### Changed

- ruff sweep across the repo: 1783 auto-fixes plus formatting of
  147 files. `PublicationStatus(str, Enum)` → `StrEnum` (UP042; safe
  under Python 3.11+, equality and serialisation behaviour unchanged).
- mypy clean: introduced `HttpxParams` `TypeAlias` in `utils/__init__.py`
  used by every adapter's `_build_params` helper to satisfy httpx's
  wider param value type. Narrowed `site_id_tokens_from_zenon_record`
  to `Mapping[str, Any]`. Narrowed BeautifulSoup `.get("href")` results
  in the ADAJ adapter via `isinstance` checks before passing to
  `_absolute_url`.

## [0.9.0] - 2026-05-18

Gnomon Bibliographische Datenbank adapter via K10plus SRU.

### Added

- **`search_gnomon`** — Gnomon Bibliographische Datenbank adapter
  (K10plus SRU, `sru.k10plus.de/opac-de-627`, `picaxml` schema). Leading
  international bibliography for classical studies: ancient Greece and Rome,
  classical archaeology, ancient history, classical philology, and the
  Hellenistic/Roman Near East. Uses `pica.all=` CQL query (all indexed
  fields) and `pica.jah` year filter. PICA+ field mapping handles both
  GND-linked records (uppercase `A`/`D` author subfields) and simple
  string entries (lowercase `a`/`d`). Subtitle from `021A/d` combined
  with main title; series from `036E/a` and publisher from `033A/n` used
  as venue fallback for book records.
- 56 tests in `tests/test_gnomon.py`.

---

## [0.8.0] - 2026-05-18

Three new Tier-2 search adapters: PropylaeumDOK, OpenEdition, IxTheo.

### Added

- **`search_propylaeum`** — PropylaeumDOK OAI-PMH adapter (EPrints 3.4,
  `archiv.ub.uni-heidelberg.de/propylaeumdok`). FID Altertumswissenschaften
  repository for classical archaeology, ancient history, and Near Eastern
  studies; multilingual DE/EN/IT/FR. Extracts DOI, EPrints ID, venue from
  `dc:source`, PDF from `dc:relation`, ISO 639-2→1 language mapping with
  heuristic fallback.
- **`search_openedition`** — OpenEdition OAI-PMH adapter
  (`metadata.openedition.org/oai`, CC0). ~600 French SSH peer-reviewed
  journals including *Syria*, *Semitica*, *Yod*, *Topoi*, *Revue des études
  anciennes*. Set filter (`journals` / `books` / `all`); multi-value
  `dc:date` handling (`info:eu-repo/date/…` fallback); multilingual
  `dc:description`/`dc:subject`.
- **`search_ixtheo`** — IxTheo / BSZ SRU adapter (`sru.bsz-bw.de/swb`,
  `picaxml` schema). Index Theologicus — leading bibliography for theology,
  biblical studies, and church history (UB Tübingen). Uses BSZ union-catalogue
  SRU because `ixtheo.de` runs a JS proof-of-work challenge. PICA+ field
  mapping: title (021A, `@` sort-marker stripping), authors (028A/028C
  family+given), DOI (004V bare / 017C URL fallback), venue (039B journal +
  031A vol/issue/pages), abstract (047I), language (010@, ISO 639-2→1),
  `startRecord` pagination.
- `Identifiers.propylaeum_id` field — stable EPrints numeric ID extracted
  from the PropylaeumDOK landing URL.
- 29 tests for `search_propylaeum` (`tests/test_propylaeum.py`).
- 32 tests for `search_openedition` (`tests/test_openedition.py`).
- 53 tests for `search_ixtheo` (`tests/test_ixtheo.py`).

---

## [0.7.4] - 2026-05-18

Document all environment variables in README.

### Added

- README: env var reference table (`CORE_API_KEY`, `DAO_PAPER_SEARCH_CONTACT_EMAIL`,
  `SEMANTIC_SCHOLAR_API_KEY`, `DAO_PAPER_SEARCH_RATE_LIMIT_MS`) with required/optional
  status, defaults, and registration links.
- README OpenCode snippet: `CORE_API_KEY` added (required for `search_core`).

---

## [0.7.3] - 2026-05-18

Privacy fix — remove personal data from public repo; configurable contact e-mail.

### Changed

- **`DAO_PAPER_SEARCH_CONTACT_EMAIL` env var** replaces all hardcoded e-mail addresses in
  adapter User-Agent / polite-pool headers (OpenAlex, Crossref, CORE, arXiv, Europe PMC,
  Zenodo, IAA, Wikidata). Default: `"anonymous"`. Set the variable to improve rate-limit
  priority on APIs that support a polite pool.
- `pyproject.toml`: author e-mail removed from `authors` field.

### Fixed

- Local filesystem paths (`/Users/patrick/…`) removed from README and all `docs/` files;
  replaced with GitHub URL or generic `/path/to/` placeholder.
- README OpenCode snippet updated: `WIKIDATA_USER_AGENT` replaced by
  `DAO_PAPER_SEARCH_CONTACT_EMAIL`; env var behaviour documented.
- German fragments (`Pfad II`, `DSGVO-konform`) translated to English.

### Added

- `src/dao_paper_search_mcp/utils/contact.py` — `CONTACT_EMAIL` constant read from
  `DAO_PAPER_SEARCH_CONTACT_EMAIL` env var; imported by all adapters and the Wikidata resolver.

---

## [0.7.2] - 2026-05-18

Datenquellen-Schicht: DOI-Normalisierung zentralisiert, Adapter-Coverage-Tests, Dubletten-Hook.

**Why:** Live-Test am 2026-05-18 (Qwen 3.5 122B, Negev-Festungen) zeigte Yahalom-Mack et al.
2015 mit `URL: [openalex.org/W2592690738]` statt DOI-Link. Schema-v2.1-Logik war korrekt —
die Exploration ergab, dass der OpenAlex-Adapter den DOI-Pfad schon richtig schrieb; der
eigentliche Handlungsbedarf war ein divergenter Pro-Adapter-Helper ohne gemeinsame
Normalisierungsstrategie und fehlende Regressions-Sperren auf Adapter-Ebene.

### Added

- `src/dao_paper_search_mcp/utils/doi.py` — zentrale `normalize_doi()`: strippt alle
  Resolver-Präfixe (`https://doi.org/`, `http://dx.doi.org/`, `info:doi/`, `doi:` …),
  lowercased (DOI-Handbook-konform, erleichtert Dubletten-Detection), gibt `None` zurück
  wenn kein `10.`-Präfix übrig bleibt.
- `src/dao_paper_search_mcp/dedup.py` — `dedupe_key(DAOPaper) -> Optional[str]`: reine
  Key-Funktion auf normalisiertem DOI als Vorbereitung für Session-6-Merge-Logik. Noch
  kein Konsument; die Funktion ist getestet und wartet auf Verkabelung.
- `tests/test_doi_normalization.py` — 17 Unit-Tests für alle Edge Cases aus Briefing §IV
  (diverse Resolver-Präfixe, Groß/Kleinschreibung, Whitespace, Leerstring, Nicht-DOI-URLs).
- `tests/test_adapter_doi_coverage.py` — parametrisierte Coverage-Matrix (7 JSON-Adapter:
  OpenAlex, Crossref, Semantic Scholar, CORE, bioRxiv, Zenodo, Zenon) plus dedizierter
  Yahalom-Mack-Regress-Test (`test_openalex_yahalom_mack_renders_doi_in_bibliography_line`).
- `tests/fixtures/openalex_yahalom_mack_2015.json` — frozen OpenAlex-Response für W2592690738
  (Yahalom-Mack et al. 2015, DOI `10.1179/0334435515z.00000000054`).
- `tests/test_dedup.py` — 4 Tests: korrekter Key, Case-Kollaps (`040X`↔`040x`), `None`
  ohne DOI, `None` bei Leerstring-DOI.

### Changed (Refactor, kein Verhaltenswechsel außer Lowercasing)

- Alle 9 JSON-basierten Adapter (`openalex`, `iaa`, `crossref`, `semantic_scholar`, `arxiv`,
  `core`, `biorxiv`, `zenon`, `zenodo`) nutzen jetzt `normalize_doi()` statt ad-hoc
  `.strip()`/`removeprefix()`-Ketten.
- Duplizierte `_strip_doi_prefix()`-Implementierungen in `openalex.py` und `iaa.py` entfernt.

### Tests

298 passed, 3 xfailed (war 285/3 nach Session 4). 24 neue Tests.

---

## [0.7.1] - 2026-05-18

Schema v2.1 — DOI/URL link appended to `authoritative_bibliography_line`.

**Why:** Live test (2026-05-18, Qwen 3.5 122B, Negev-Festungen-Frage) showed
that Schema v2's `authoritative_bibliography_line` was Plain-Text with no
clickable links. Because Qwen 3.5 122B copies the field verbatim (exactly the
intended Single-Source-of-Truth behaviour), bibliography entries appeared as
bare author-date strings. The fix: the tool now appends the link, so the
literal-copy model produces linked references without reconstruction.

### Fixed

- `build_bibliography_line()` appends a DOI Markdown link
  (`DOI: [10.xxx](https://doi.org/10.xxx)`) when a DOI is registered, or a
  shortened URL link (`URL: [domain/…](url)`) when only a `primary_url` is
  available. No link is appended when neither is present.

### Added

- `_shorten_url_for_label()` helper — truncates long paths to `"domain/…"` so
  non-DOI URLs don't overflow bibliography lines.

### Tests

274 passed (was 271). 3 new tests: `test_shorten_url_for_label`,
`test_bibliography_line_no_doi_no_url_no_append`,
`test_bibliography_line_url_fallback_when_no_doi`.

---

## [0.7.0] - 2026-05-18

Schema v2 — radical inline-citation simplification plus structural
hallucination protection.

**Why:** Four iterations of agent testing (2026-05-15) showed three
divergent model behaviours on the v0.6.x multi-variant schema. Qwen
3.5 122B copied fields verbatim and reflexively picked
`markdown_domain` → `[(doi.org)](url)` instead of Author-Year.
Ring 2.6 1T ignored the schema entirely and rendered Author-Year
itself. Qwen 3.6 Plus mixed and matched. A Mistral Medium 3.5 run
(2026-05-18) added a new failure mode: the agent assigned the same
DOI to two different authors in one bibliography (`Aharoni 1976` vs.
`Finkelstein 1999`, identical DOI/title/pages), reconstructing the
author-year from training knowledge instead of the tool output.

### Breaking — `InlineCitation` schema collapse

Twelve fields removed:

- `primary_url`, `display_domain`
- `display_label_authoryear`, `display_label_domain`,
  `display_label_domain_title`, `display_label_doi`
- `markdown_authoryear`, `markdown_domain`, `markdown_domain_title`,
  `markdown_doi`
- `markdown_recommended`, `markdown_bibliography`

Five fields remain:

- `url` — the canonical link (replaces `primary_url`).
- `markdown` — single context-sensitive Inline-Markdown link, cascade
  Author-Year → Domain-Title → Domain → `fallback_text`, with
  `⚠️`-prefix for aggregator and warn-flagged hits.
- `authoritative_authors_label` (new) — plain-text Author-Year string
  (`"Finkelstein 1999"`) so agents render their own form from
  tool-authoritative data instead of training knowledge.
- `authoritative_bibliography_line` (new) — full reference-list line
  (`"Finkelstein, I. (1999). Title. *BASOR* 314, 55–70."`) for
  verbatim copy into the bibliography section. `None` when venue
  metadata is incomplete; in that case the agent must fall back to
  Author-Year + URL/DOI rather than reconstructing.
- `fallback_text` — unchanged.

### Added — `Venue` sub-model

New `models.Venue` (`name`, `volume`, `issue`, `pages`). Adapters
populate it from their API response and `build_inline_citation()`
threads it into `build_bibliography_line()`. All 10 adapters
(crossref, openalex, semantic_scholar, arxiv, zenon, iaa, adaj, core,
zenodo, biorxiv) pass `venue=...` to the builder.

### Added — inline author-label rules

- 1 author → `"Cohen 1979"`
- 2 authors → `"Cohen & Yisrael 1995"`
- 3 authors → `"Boaretto, Finkelstein & Shahack-Gross 2010"` (explicit,
  no et al. — three names still fit comfortably and read cleanly in
  prose)
- ≥4 authors → `"Bruins et al. 2011"`
- Particle names (`van der Plicht`, `von Daniken`) stay intact in both
  inline and bibliography forms; new `_PARTICLES` whitelist preserves
  multi-token family names across "Family, Given Particle" and
  "Given Particle Family" author-string shapes.

### Added — bibliography author rules

Full family + initial form (no et al. in the bibliography). Oxford
comma before the final `&`. Example:
`"Boaretto, E., Finkelstein, I., & Shahack-Gross, R."`.

### Tests

268 passed (was 241). 36 new and migrated tests in
`test_inline_citation.py` (single-author / two-author / three-author
explicit / et al. / particle / aggregator / print-only / Test 5
hallucination protection / venue cascade / authoritative label
edge cases).

### Title truncation

`_TITLE_MAX_LEN` raised from 50 to 60 characters for the
Domain-Title form (Briefing §II.B).

## [0.6.4] - 2026-05-15

Total domain-field blackout for DOI hits. v0.6.3 hid
`markdown_domain` and `display_label_domain` when a DOI was
registered. The agent in the next daily-driver run fixed body-text
rendering (now correctly Author-Year form) but **still rendered
`[(doi.org)](url)` in every bibliography entry**. The agent was
constructing the label from the remaining domain-revealing fields:
`display_domain` (value `"doi.org"`) and `markdown_domain_title`
(label `"(doi.org — Title)"`).

v0.6.4 hides those too. For DOI-bearing hits the only
domain-revealing trace left is parseable from `primary_url` itself,
which is harder for the agent to reach reflexively when constructing
a templated bibliography entry from individual fields.

### Changed
- `InlineCitation.display_domain`, `markdown_domain_title`, and
  `display_label_domain_title` are now `None` when
  `identifiers.doi` is set. These joined `markdown_domain` and
  `display_label_domain` (already hidden since v0.6.3) in the
  DOI-hit blackout.
- For non-DOI sources (Zenon, IAA pre-DataCite, ADAJ chapters,
  OpenAlex records without DOI, etc.) all these fields keep their
  previous behaviour. `[(zenon.dainst.org)]` and friends remain
  legitimate source-hint labels.

### Tests
- 2 updated tests reflecting the v0.6.4 blackout assertions.
- 256 unit tests passing, 3 xfailed.

### Why this iteration
Four converging daily-driver runs (v0.6.0, v0.6.1, v0.6.2, v0.6.3)
proved that the agent has a strong prior for rendering
`[(doi.org)](url)` in bibliography entries — it will construct this
label from any domain-revealing field we expose. The final
schema-side intervention is total field removal.

If v0.6.4 *still* doesn't suppress the rendering, the agent is
parsing `primary_url` directly to extract the domain, and
schema-side levers are exhausted. The fallback would be prompt-side
reinforcement via `~/.config/opencode/agent/research.md` — see
`docs/2026-05-15-research-md-snippet.md` for the prepared snippet.

## [0.6.3] - 2026-05-15

Hide the bare-domain variant from public exposure when a DOI is
registered. Three converging daily-driver runs (v0.6.0, v0.6.1,
v0.6.2) showed the agent reflexively picking ``markdown_domain``
(``[(doi.org)](url)``) for both body-text and bibliography
rendering — ignoring the docstring guidance pointing at
``markdown_recommended`` (Author-Year form) and the context-named
pflichtfeld ``markdown_bibliography`` (DOI-string form).

When a DOI exists, the bare-domain label is structurally useless —
it tells the reader nothing about *which* DOI. The Author-Year and
DOI-string variants are both already exposed and both more
informative. Removing the noise variant for DOI hits forces the
agent into the useful subset.

### Changed
- ``InlineCitation.markdown_domain`` and
  ``InlineCitation.display_label_domain`` are now ``None`` when
  ``identifiers.doi`` is set. For non-DOI sources (Zenon, IAA records
  pre-DataCite, ADAJ chapters, etc.) these fields keep their previous
  behaviour — ``[(zenon.dainst.org)]`` etc. remain legitimate
  source-hint labels.
- The cascade fallbacks inside ``markdown_recommended`` and
  ``markdown_bibliography`` still use the full domain form internally;
  only the public field is hidden.
- ``DAOPaper`` model docstring explains the new constraint and its
  rationale (three converging runs of reflexive-domain-preference
  by the agent).

### Tests
- 1 updated test (the previous ``markdown_domain`` assertion for a
  DOI hit now asserts ``None``).
- 1 new test ``test_markdown_domain_hidden_for_doi_hits_visible_otherwise``
  pinning the new behaviour and verifying non-DOI hits are unaffected.
- 256 unit tests passing, 3 xfailed.

### Non-breaking
``markdown_domain`` was always ``Optional[str]`` in the schema, so
existing consumers that read it ``is not None`` already handled the
None case. Callers that relied on a domain-form for DOI hits should
switch to ``markdown_doi`` (DOI-string label) or ``markdown_recommended``
(Author-Year label) — both produce more informative output.

## [0.6.2] - 2026-05-15

Structural fix for the bibliography-rendering issue. v0.6.0 added the
`markdown_doi` variant; v0.6.2 makes the agent actually use it.

Observed in two consecutive daily-driver runs (2026-05-15): the agent
correctly rendered Author-Year inline citations in the body text but
kept rendering bibliography entries as `[(doi.org)](url)`. The
`markdown_doi` field was present in the tool output but the agent
preferred the domain-form anyway. Docstring instruction
("prefer markdown_doi for bibliography") was not strong enough to
overcome the agent's default mental model for footnote-style links.

Output-shape lock-in (again): when prompt hints lose to default
patterns, the fix is to make the field structurally unambiguous.

### Added
- `InlineCitation.markdown_bibliography` — **always set**, never None.
  The bibliography counterpart to `markdown_recommended`. Cascade:
  DOI-form when DOI present → Author-Year link → Domain-Title link →
  Domain-only link → plain `fallback_text`. ⚠️-prefix pre-applied for
  aggregator / warn-flagged hits.
- 4 new unit tests in `tests/test_inline_citation.py` covering the
  cascade (DOI → Author-Year → Domain-Title → fallback) and the
  aggregator override.

### Changed
- All 10 search-tool docstrings updated: bibliography rendering
  guidance changed from *"prefer `markdown_doi` when present"* to
  *"copy `markdown_bibliography` verbatim"*. Stronger signal — one
  field, one purpose, no field-picking required.
- `DAOPaper` model docstring and README "Inline citations" section
  updated to document the new field and its semantics.

### Non-breaking
Schema extension is additive. `markdown_doi` remains for callers who
want the raw DOI variant. `markdown_recommended` is unchanged for
body-text rendering. Existing consumers are unaffected.

## [0.6.1] - 2026-05-15

Fixes a regression observed in the first v0.6.0 daily-driver run: the
`search_iaa` tool timed out at the MCP layer (error -32001) when
called without a `collection` filter. Root cause: the IAA OAI server
takes 30+ seconds per page when no `set=` filter is applied, exceeding
the 30 s per-request HTTP timeout. Probed: `ListRecords` with no
filter returns first 100 records in 34.5 s; with `set=publication:atiqot`
in 7.6 s; with set + 2-year window in 4.6 s.

### Fixed
- `search_iaa(collection=None)` now defaults to `collection="atiqot"`
  rather than the slow no-set path. To explicitly search the entire
  IAA archive (slow), pass `collection="all"` and always combine with
  a `year_from`/`year_to` window.
- Added a 40 s wall-clock budget to the pagination loop. When
  exhausted, returns whatever matches have accumulated with a
  warning logged — partial results beat timeout errors. Reduced
  page cap from 5 to 3 (matches the budget envelope).
- Tool docstring spells out the performance characteristics: typical
  page latency ranges, budget behaviour, when to use `collection="all"`.

### Tests
- 4 new unit tests in `tests/test_iaa.py` covering the new default
  (`collection=None` → atiqot) and the `collection="all"` escape
  hatch. 251 unit tests passing, 3 xfailed.

## [0.6.0] - 2026-05-15

Bibliography-friendly DOI rendering. Observed live: at the end of a
research-stand document the agent rendered every reference's link as
`[(doi.org)](https://doi.org/...)` instead of showing the DOI string
in the visible label. The schema didn't expose a DOI-string variant —
it only had Author-Year, domain, and domain-title. Sprint 6 adds that
variant and tells the agent (via tool docstrings + model docstring)
when to pick it over the body-text default.

### Added
- `InlineCitation.display_label_doi` — the bare DOI string (e.g.
  `"10.1179/tav.1984.1984.2.189"`) when a DOI is registered; `None`
  otherwise.
- `InlineCitation.markdown_doi` — pre-rendered Markdown link with the
  DOI string in the visible label, e.g.
  `[(10.1179/tav.1984.1984.2.189)](https://doi.org/10.1179/...)`. The
  URL still resolves via `doi.org`; only the label changes from
  `doi.org` to the DOI itself, which is what scholarly readers expect
  in bibliography / reference-list entries.
- Two new unit tests in `tests/test_inline_citation.py` covering
  `markdown_doi` set / unset behaviour.

### Changed
- Tool docstrings on all 10 search adapters now explicitly hint:
  *"For bibliography or reference-list entries, prefer
  `inline_citation.markdown_doi` when present."*
- `DAOPaper` model docstring documents the per-context variant
  selection (body-text → recommended; bibliography → DOI; web-hit
  → domain-title; print-only → fallback).
- README "Inline citations" section now lists `markdown_doi` /
  `display_label_doi` and explains per-context variant selection.

### Non-breaking
Schema extension is additive. Existing consumers reading
`markdown_recommended` for body text are unaffected.

## [0.5.0] - 2026-05-15

The IAA-MVP-incomplete asterisk is gone. `search_iaa` now talks
OAI-PMH to `publications.iaa.org.il/do/oai/` instead of trying to
scrape a JS-rendered search HTML, and every IAA record carries a
DataCite DOI (prefix `10.70967/`) so inline citations get the
Author-Year form against `doi.org` for free.

### Changed
- **`search_iaa` reimplemented on OAI-PMH.** Server-side filtering by
  collection (`atiqot` / `ha-esi` / `ha-hebrew` / `esi-english` /
  `iaa-books` / `favissa` / `cornerstone` / `ha-esi-bilingual`) and
  year range; client-side AND-of-tokens keyword matching against
  title + description + subject + authors. Paginates via OAI
  `resumptionToken` up to a 20-page safety cap (~2000 records).
  21 unit tests in `tests/test_iaa.py`. See
  `docs/2026-05-15-iaa-solr-probe.md` for the full sondierungsbericht.
- **`IAAUnavailableError` removed.** The HTML-empty-`#results-list`
  tripwire is obsolete now that OAI-PMH provides a clean structured
  endpoint. Callers that handled the exception type can drop it.
- **`search_iaa` argument `report_type` renamed to `collection`** with
  expanded vocabulary covering all eight IAA-Publications collections
  (was three: `report` / `atiqot` / `ha-esi`). Raw OAI setSpec
  passthrough also supported.
- Verification suite's `iaa_carmi_segal_2007` fingerprint now uses
  the new `collection`/`year_from`/`year_to` signature; xfail still
  honoured pending live-probe confirmation, will flip to expected
  pass after the daily-driver run.
- Removed the obsolete HTML fixtures
  `tests/fixtures/iaa_search_empty.html` and
  `tests/fixtures/iaa_search_with_results.html`.

### Added
- `docs/2026-05-15-iaa-solr-probe.md` — sondierungsbericht documenting
  the dead `/do/search/results/json` route (stale 2019 JS bundle),
  the OAI-PMH endpoint discovery, and the implementation plan that
  drove this release.

## [0.4.0] - 2026-05-15

First tagged release. Captures the initial MVP (Zenon/IAA/ADAJ +
resolvers), the inline_citation schema rollout, and the four Pfad II
sprints that selectively reimplement the paper-search-mcp adapters
most relevant to DAO/Digital-Humanities research.

### Added (Pfad II Sprint 4 — preprint currency)
- `search_biorxiv` MCP tool for bioRxiv + medRxiv preprints. Backend
  is Europe PMC's `SRC:PPR`-filtered search (bioRxiv's native
  `api.biorxiv.org` doesn't support free-text queries); the adapter
  filters Europe PMC results to bioRxiv/medRxiv content client-side
  via `journalTitle` so callers don't pick up ResearchSquare / OSF /
  SSRN preprints they didn't ask for. `include_medrxiv` toggle
  (default True) gates medRxiv content. Primary use case: Levant
  aDNA / paleogenomic preprints (Lazaridis, Feldman, Harney, Reich
  Lab) that sit on bioRxiv 6–12 months before journal publication.
  25 unit tests in `tests/test_biorxiv.py`.
- `Identifiers.europepmc_id` field. Inline-citation builder gains a
  `europepmc.org/article/PPR/{id}` fallback below CORE for very-recent
  preprints whose DOI hasn't reached Europe PMC's index yet. Most
  records still resolve via `10.1101/...` DOI in practice.

### Added (Pfad II Sprint 3 — OA aggregator + research repository)
- `search_core` MCP tool against `api.core.ac.uk/v3/search/works`.
  Requires `CORE_API_KEY` (free tier registerable at
  https://core.ac.uk/services/api); without it the adapter raises
  `CoreMissingApiKey` rather than firing an unauthenticated 401 —
  explicit config error beats silent failure. Aggregator detection:
  `dataProvider` entries matching ResearchGate / Academia.edu /
  Google Books / CiteSeerX flip `audit.aggregator=True` and
  `audit.warn_marker=True`, so the inline-citation builder prepends
  ⚠️ and picks the domain-title variant — the secondary-source nature
  is structurally visible. Document-type verification_note surfaces
  theses / working papers / reports so the agent can weight them.
  18 unit tests in `tests/test_core.py`.
- `search_zenodo` MCP tool against `zenodo.org/api/records`. No API
  key. Every Zenodo record has a DOI (`10.5281/zenodo.<int>`) so
  Author-Year form is guaranteed. Non-article resource types
  (dataset, software, presentation, poster, thesis) get a
  `audit.verification_note=resource_type=<type>` hint without setting
  warn_marker — software DOIs are legitimate citation targets, just
  not journal articles. HTML in descriptions is stripped to plain
  text for `DAOPaper.abstract`. 18 unit tests in `tests/test_zenodo.py`.
- `Identifiers.core_id` field. Inline-citation builder gains a CORE
  landing fallback (`https://core.ac.uk/works/{id}`) below
  Semantic Scholar, because CORE is itself an aggregator surface for
  institutional repos.

### Migration documentation
- `docs/2026-05-15-paper-search-mcp-migration.md` — step-by-step
  walkthrough for switching off `paper-search-mcp` in OpenCode and
  routing the six cross-platform queries through this server instead.
  Includes dual-run period, smoke test, rollback path, env-var
  checklist.

### Added (Pfad II Sprint 2 — citation graph + preprints)
- `search_semantic_scholar` MCP tool against
  `api.semanticscholar.org/graph/v1/paper/search`. Optional API key
  via `SEMANTIC_SCHOLAR_API_KEY` env var lifts the public bucket's
  ~100-req/min ceiling. About 70% of hits carry a DOI; the rest are
  identified via the ArXiv ID (routed to the new `Identifiers.arxiv_id`
  field) or the S2 paperId. `citationCount` is surfaced via
  `audit.verification_note` as a soft ranking signal. 19 unit tests
  in `tests/test_semantic_scholar.py`.
- `search_arxiv` MCP tool against `export.arxiv.org/api/query`.
  Atom XML parsed with stdlib ElementTree (no new dependency). Naïve
  free-text queries are auto-wrapped in `all:` so the agent doesn't
  need to know arXiv's Lucene-style prefixes; power users can still
  pass the full DSL. Year filtering is encoded as
  `submittedDate:[…]` ANDed into search_query because arXiv has no
  separate year parameter. Version suffixes (`v1`, `v2`) are stripped
  from the canonical arXiv ID. When a preprint gained a journal DOI
  later (`arxiv:doi`), the DOI wins primary_url. 16 unit tests in
  `tests/test_arxiv.py`.
- `Identifiers.semantic_scholar_id` and `Identifiers.arxiv_id` fields
  on the schema. Inline-citation builder gains URL fallbacks for both,
  with arXiv ranked above S2 because arxiv.org is the source
  repository for preprints while S2 is a pure indexer — when a paper
  has both, arxiv.org is the canonical anchor.

### Added (Pfad II Sprint 1 — cross-platform adapters)
- `search_crossref` MCP tool against `api.crossref.org/works`. Polite-pool
  User-Agent with `mailto:` for higher rate limits. Every hit carries a DOI
  so `inline_citation.markdown_recommended` is always `[(Author Year)](https://doi.org/…)`.
  Personal authors only — corporate authors are dropped from the authors
  list because they distort the Author-Year citation form. Items without
  a DOI are dropped entirely. JATS markup in abstracts is stripped to
  plain text. 21 unit tests in `tests/test_crossref.py`.
- `search_openalex` MCP tool against `api.openalex.org/works`. Polite-pool
  via `mailto=` query parameter. DOI URLs (`https://doi.org/10.x/y`) are
  normalised to bare DOI form; OpenAlex Work IDs are stripped to the
  `W<digits>` form. Abstracts are reconstructed from OpenAlex's inverted
  index (`{word: [positions]}`) into plain text. Authorships are flipped
  from "Given Family" to "Family, Given" so the Author-Year builder picks
  the correct family name. Hits without either DOI or OpenAlex ID are
  dropped — no fabricated anchors. 19 unit tests in `tests/test_openalex.py`.

### Added
- `inline_citation` block on every `DAOPaper`: pre-rendered Markdown with
  three variants (`markdown_authoryear` / `markdown_domain` /
  `markdown_domain_title`) plus a `markdown_recommended` first-choice
  string. Builder picks the recommended variant heuristically and
  pre-applies the ⚠️-prefix when `audit.warn_marker` or
  `audit.aggregator` is set. Agent copies the string verbatim — output
  shape now structurally enforces the AGENTS.md inline-link rule
  instead of relying on prompt-side guidance.
- `Identifiers` and `Audit` Pydantic models on `DAOPaper` (additive,
  coexist with the legacy `doi_or_id` prefixed string). `Identifiers`
  exposes structured `doi` / `openalex_id` / `zenon_id` / `iaa_pub_id`
  / `adaj_id`; `Audit` exposes `primary_source` / `aggregator` /
  `verification_note` / `warn_marker`.
- Zenon adapter extracts external DOIs from `record["urls"]` and
  `record["DOI"]`; IAA adapter scans block text for DOI patterns;
  ADAJ adapter sets `audit.warn_marker` when `verification_note` fires
  (e.g. `publication_type` mismatch).
- 17 new unit tests in `tests/test_inline_citation.py` covering the
  source-priority table, three Markdown variants, aggregator handling,
  ≥3-author et-al form, ≤50-char title truncation with single-character
  ellipsis, and the ⚠️-prefix gating rules.
- Tool docstrings on `search_zenon` / `search_iaa` / `search_adaj` and
  the `DAOPaper` model now explicitly instruct the agent to copy
  `inline_citation.markdown_recommended` verbatim — discoverability
  fix so the new field actually gets used.

### Added (earlier in this Unreleased block)
- `resolve_site` MCP tool against `iDAI.gazetteer`
  (`gazetteer.dainst.org`). Returns canonical name, gazId, multilingual
  name variants, types, coordinates, parent/ancestor hierarchy, and
  Pleiades + GeoNames cross-refs.
- Zenon search results now auto-populate `DAOPaper.site_ids` from the
  upstream `DAILinks.gazetteer` cross-links. Each link becomes a
  `gazetteer:<gazId>` token in the same record, so agents get
  authoritative place anchoring with zero extra calls.
- `ResolvedSite` Pydantic model for the new resolver output.

### Note (Tier-2 bibliography portals)
- Investigated Propylaeum (BSB Munich) and IxTheo (Tübingen): both
  serve bot-protection JS challenges. Persée and OpenEdition both
  ship React frontends with no SSR results. Tier-2 bibliography
  coverage therefore requires Playwright (post-MVP) or stays
  uncovered. We pivoted to the gazetteer integration instead — same
  Iteration-2 scope, but with a clean JSON API and direct synergy
  with Zenon's existing DAILinks.

### Added (earlier in this changelog block)
- Acceptance test suite (`tests/test_verification_suite.py`) with the
  five frozen reference fingerprints from the briefing (Abschnitt VII).
  The non-negotiable contract — the Ben-Ami 2026 Levant 58(1)
  hallucination must return no match via Zenon — passes. Three
  references are xfail until upstream coverage expands:
  - Ben-Ami 2024 *Levant*: Zenon does not yet index 2024 *Levant* issues
  - Bienkowski/Tebes 2024 *PEQ*: same for 2024 *PEQ* issues
  - Carmi/Segal 2007 IAA ¹⁴C: IAA backend is JS-only (see `search_iaa`)
  The Cohen/Yisrael 1995 reference resolves via the companion Israel
  Museum catalog *On the road to Edom: discoveries from 'En Ḥaẓeva*.
- `resolve_author` MCP tool with three-layer resolution: DAO override
  YAML > Wikidata SPARQL > GND (lobid.org) fallback. Seeded with 7 DAO
  override entries including the "Avraham Rosen" → "Steven A. Rosen"
  hallucination correction. Overrides short-circuit before any upstream
  call so we never waste Wikidata budget on names we already know.
- `search_adaj` MCP tool for the DoA Publication Archive
  (publication.doa.gov.jo). Covers ADAJ, SHAJ, Munjazat, JERD, and
  Athar — broader than the briefing assumed. Year filtering is applied
  client-side because the upstream GET search ignores year parameters.
- `search_iaa` MCP tool for IAA Publications. **MVP-incomplete**: the
  IAA backend currently renders search results client-side via
  JavaScript, so the tool raises `IAAUnavailableError` rather than
  returning silently empty (anti-silent-failure tripwire). The parser is
  ready for server-rendered results so no code change is needed when
  upstream SSR is restored or a playwright fallback is added post-MVP.
  See README "Known limitations".

[Unreleased]: https://github.com/leiverkus/dao-paper-search-mcp/compare/v0.7.4...HEAD
[0.7.4]: https://github.com/leiverkus/dao-paper-search-mcp/compare/v0.7.3...v0.7.4
[0.7.3]: https://github.com/leiverkus/dao-paper-search-mcp/compare/v0.7.2...v0.7.3
[0.7.2]: https://github.com/leiverkus/dao-paper-search-mcp/compare/v0.7.1...v0.7.2
[0.7.1]: https://github.com/leiverkus/dao-paper-search-mcp/compare/v0.7.0...v0.7.1
[0.7.0]: https://github.com/leiverkus/dao-paper-search-mcp/compare/v0.6.4...v0.7.0
[0.6.4]: https://github.com/leiverkus/dao-paper-search-mcp/releases/tag/v0.6.4
[0.6.3]: https://github.com/leiverkus/dao-paper-search-mcp/releases/tag/v0.6.3
[0.6.2]: https://github.com/leiverkus/dao-paper-search-mcp/releases/tag/v0.6.2
[0.6.1]: https://github.com/leiverkus/dao-paper-search-mcp/releases/tag/v0.6.1
[0.6.0]: https://github.com/leiverkus/dao-paper-search-mcp/releases/tag/v0.6.0
[0.5.0]: https://github.com/leiverkus/dao-paper-search-mcp/releases/tag/v0.5.0
[0.4.0]: https://github.com/leiverkus/dao-paper-search-mcp/releases/tag/v0.4.0
