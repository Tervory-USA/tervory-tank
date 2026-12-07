# market.series_fetch

## 1.9.0 — counts Market Lab's USPTO feed

- Market Lab made USPTO a copied feed (tervory-market-lab #26): 19 copied sources instead of 18. The readable-publisher-link case in `evals/feed_cases.py` now expects 18, plus one when the mirror's `uspto` source is copied, so this version passes against Tank's mirror both before and after Market Lab's lock pull request; the new source's publisher link gets the same checks as the others.
- Every other file is byte-for-byte 1.8.0 apart from `skill.yaml`'s version, so every approved case fingerprint carries over.
- Earlier versions are untouched. Approved packages are immutable, so this is a new version.

## 1.8.0 — agents/market_lab/core/pure.py read from Tank's mirror, no bundled copy

- No `pure.py`: the previous version kept a byte-for-byte copy of Market Lab's `agents/market_lab/core/pure.py`. `run.py` and `evals/feed_cases.py` now load that file from Tank's mirror of Market Lab through `_owned()`, which walks up from the package to `agents/market_lab/core/pure.py`. Tank's engine image ships it at `/app/agents/market_lab/core/pure.py` (Gate 1 Tank pull request "ship the mirrored files skills read"). A change by Market Lab now reaches this skill through Market Lab's own lock pull request in Tank, where this version's evals run against it.
- `evals/cases.jsonl` and every other file are byte-for-byte 1.7.0 apart from those loaders and `skill.yaml`'s version. Because `pure.py` no longer sits beside the package, `run.py` resolves a relative `fixtures` folder against the package itself (what `pure.py` found first before), and the one offline feed case that calls `pure.py` directly passes that folder; the case still checks that a listing needs an engine, so every approved case fingerprint carries over and the evals give the same result.
- Earlier versions are untouched. Approved packages are immutable, so this is a new version.

## 1.7.0 — feeds read from Tank's Market Lab mirror, no bundled copy

- No `feeds/` folder. `pure.py` is unchanged from 1.6.0: with no bundle beside it, its `_feeds_root()` walks up to `agents/market_lab/feeds`, which is Tank's mirror of Market Lab and is shipped in Tank's image at `/app/agents/market_lab/feeds`. A Market Lab change now reaches this skill through Market Lab's own lock pull request in Tank, where this version's evals and offline feed cases run against the new feeds. No copy of Market Lab's feeds is left in this package to drift (lock pull request #1186 went red on exactly that). `pure.py` is still byte-for-byte Market Lab's `agents/market_lab/core/pure.py`, as in every earlier version; reading it from the mirror too would change `run.py`'s loader and is left for a later version.
- `evals/cases.jsonl` and `pure.py` are byte-for-byte 1.6.0, so every approved case fingerprint carries over. `run.py` and `evals/feed_cases.py` change only in a comment and a docstring that named the bundle. Fixtures are unchanged.
- Needs Tank's image to ship `agents/market_lab/feeds` (Tank pull request "ship Market Lab's feeds in the engine image"). Merge that first.
- Versions 1.0.0 to 1.6.0 are untouched. Approved packages are immutable (#487), so this is a new version.

## 1.6.0 — typed source arguments

- Snapshot the canonical typed source constructor without changing catalog values or eval cases. Keep all prior Tank versions unchanged.
- Preserve sanitized FRED read failures without a lint suppression.

## 1.4.0
- Refresh the room feed dependency snapshot for ML3: bounded read-only POST support and the reviewed intel licence gate. No approved package changes.
- Reuse 1.3.0 entry point, pure logic, fixtures and all imported eval cases unchanged. Add offline cases for the shared transport and commercial-use guard. No model, provider, key or policy change.

## 1.3.0
- Minor version: the feed dependency closure is refreshed from Market Lab. 9 bundled files changed (adapters, runner, fetch, live, keys, licences, reader, engines/ffl sources and lists) and `feeds/keyless.py` is new: `adapters.py` now imports it at module level. That brings 22 bundled Python/SQL files, all byte-matching `agents/market_lab/feeds/`.
- New runtime dependency: `keyless.py` imports `feedparser`, so `tank/requirements.txt` pins `feedparser==6.0.14` (the same pin as `agents/market_lab/feeds/requirements.txt`). Tank's image had no feedparser before.
- Entry point (`run.py`), pure series logic (`pure.py`), fixtures and every 1.2.1 eval case line are unchanged, so approved case fingerprints carry over.
- `evals/feed_cases.py`: the readable-publisher-link check now counts 18 bulk sources (+ comtrade_preview, searxng, sec_edgar, port_nynj).
- Versions 1.0.0 to 1.2.1 are untouched. Approved packages are immutable (#487), so this is a new version rather than a patch.

## 1.2.1
- Eval-only patch. Every case line of 1.2.0 is kept byte-for-byte, and the 3 case lines of the version approved on the other Tank box are added back verbatim, so neither box's approved fingerprints are dropped. Runtime code is copied unchanged from 1.2.0. Version 1.2.0 is untouched.

## 1.2.0
- Build from 1.1.1 and preserve all five of its eval cases verbatim, including decimal CSV observations and empty-input refusal. Add county and Texas listing cases using the same input/expected shape required by Tank's startup importer.
- Keep missing-engine and unknown-adapter exception checks in ordinary package-local tests in `evals/feed_cases.py`, outside the imported eval case file and pytest autocollection. The isolated runtime test invokes them explicitly.
- Refresh the feed dependency closure from Market Lab, including the new published-table helper. Preserve the entry point, pure series logic and three listing/geography fixtures from 1.1.1. No new provider, key, dependency or schema change.
- Test baseline case hashes, startup-compatible case shapes, bundled-file parity, isolated eval execution and the real Tank startup against local Postgres.
- Versions 1.0.0, 1.1.0 and 1.1.1 remain untouched.

## 1.1.1

Eval-only patch: adds refusal evidence and deterministic expectations. Runtime code is copied unchanged from 1.1.0. Existing versions are untouched.
