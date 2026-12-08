"""Build a Next.js site from a short brief and check it before returning.

The project is packed to /data/builds/<tenant>/<slug>/<n>.tar.gz. Brand colours
and fonts become CSS variables and Tailwind tokens. Components do not carry
hard-coded colours. Checks use the npm cache baked into the image, so a run
can stay offline.
"""

from __future__ import annotations

import hashlib
import asyncio
import json
import os
import re
import shutil
import signal
import tarfile
import tempfile
from pathlib import Path
from typing import Any
from uuid import UUID

_SLUG = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
_PAGE = re.compile(r"^[a-z][a-z0-9]*(?:-[a-z0-9]+)*$")
_TENANT = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,80}$")
_LOCALE = re.compile(r"^[a-z]{2}(?:-[A-Z]{2})?$")
_COLOUR = re.compile(r"^#(?:[0-9A-Fa-f]{3}|[0-9A-Fa-f]{6}|[0-9A-Fa-f]{8})$")
_TOKEN = re.compile(r"^[a-z][a-z0-9]*(?:-[a-z0-9]+)*$")
_FONT = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 .+-]{0,60}$")
_LOGO = re.compile(r"^https://[A-Za-z0-9._~:/?#\[\]@!$&'()*+,;=%-]{1,500}$")

_CORE_COLOURS = ("ink", "paper", "accent", "line")
_CORE_FONTS = ("heading", "body")
_STANDARD_PAGES = ("home", "about", "contact", "privacy")
_IGNORED_PAGES = {"404", "not-found"}
_SKIP_DIRS = {"node_modules", ".next", "playwright-report", "test-results", ".lighthouseci", ".open-next", ".wrangler", "out", ".quality-checks.json", ".k6-check.json"}
_LABELS = {"home": "Home", "about": "About", "contact": "Contact", "privacy": "Privacy", "quote": "Request a quote"}
# Kept only when the brief asks for it: a public quote request page (app/quote, app/api/quote).
_OPTIONAL_PAGES = ("quote",)
_CHECKS = (
    ("npm ci", 240),
    ("npm run lint", 180),
    ("npm run build", 240),
    ("npm test", 180),
)


try:
    from agents.tisan.storage import atomic_json, durable_root, tenant_folder
except ModuleNotFoundError:
    from storage import atomic_json, durable_root, tenant_folder


class ScaffoldError(ValueError):
    """The brief is not safe to build."""


def template_dir() -> Path:
    raw = os.environ.get("TISAN_TEMPLATE", "").strip()
    if raw:
        path = Path(raw)
    else:
        path = Path(__file__).resolve().parent / "templates" / "next-site"
    if not (path / "package.json").is_file():
        raise ScaffoldError("the next-site template is missing")
    return path


def _text(value: Any, field: str, *, limit: int) -> str:
    if not isinstance(value, str):
        raise ScaffoldError(f"{field} must be text")
    cleaned = value.strip()
    if not cleaned or len(cleaned) > limit or any(ord(ch) < 32 for ch in cleaned):
        raise ScaffoldError(f"{field} is empty or too long")
    return cleaned


def _mapping(value: Any, field: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ScaffoldError(f"{field} must be an object")
    return value


def validate(payload: dict[str, Any]) -> dict[str, Any]:
    """Return a normalised brief, or raise ScaffoldError."""
    if not isinstance(payload, dict):
        raise ScaffoldError("input must be an object")
    name = _text(payload.get("name"), "name", limit=80)
    slug = _text(payload.get("slug"), "slug", limit=60)
    if _SLUG.fullmatch(slug) is None:
        raise ScaffoldError("slug must be lowercase words separated by hyphens")
    locale_raw = payload.get("locale", "en")
    locale = _text(locale_raw, "locale", limit=10)
    if _LOCALE.fullmatch(locale) is None:
        raise ScaffoldError("locale must look like en or en-GB")
    pages = _pages(payload.get("pages"))
    brand = _mapping(payload.get("brand"), "brand")
    colours = _colours(_mapping(brand.get("colours"), "brand.colours"))
    fonts = _fonts(_mapping(brand.get("fonts"), "brand.fonts"))
    logo = _logo(brand.get("logo_url"))
    result = {
        "name": name,
        "slug": slug,
        "locale": locale,
        "pages": pages,
        "colours": colours,
        "fonts": fonts,
        "logo_url": logo,
    }
    copies = {item["name"]: str(UUID(item["copy"])) for item in (payload.get("pages") or [])
              if isinstance(item, dict) and item.get("copy") is not None and item["name"] in pages}
    if copies:
        result["copies"] = copies
    return result


def _pages(value: Any) -> list[str]:
    if value is None:
        value = list(_STANDARD_PAGES)
    if not isinstance(value, list) or not value or len(value) > 20:
        raise ScaffoldError("pages must be a short list")
    seen: list[str] = []
    for item in value:
        if isinstance(item, dict):
            if item.get("name") in seen:
                raise ScaffoldError("a page name is not valid")
            if set(item) - {"name", "copy"}:
                raise ScaffoldError("a page name is not valid")
            if item.get("copy") is not None:
                try:
                    UUID(item["copy"])
                except (ValueError, TypeError, AttributeError):
                    raise ScaffoldError("a page name is not valid") from None
            item = item.get("name")
        if not isinstance(item, str) or _PAGE.fullmatch(item) is None or len(item) > 40:
            raise ScaffoldError("a page name is not valid")
        if item in _IGNORED_PAGES or item in seen:
            continue
        seen.append(item)
    if "home" not in seen:
        seen.insert(0, "home")
    return seen


def _colours(raw: dict[str, Any]) -> dict[str, str]:
    colours: dict[str, str] = {}
    for key, value in raw.items():
        if not isinstance(key, str) or _TOKEN.fullmatch(key) is None or len(key) > 40:
            raise ScaffoldError("a colour name is not valid")
        if not isinstance(value, str) or _COLOUR.fullmatch(value.strip()) is None:
            raise ScaffoldError(f"colour {key} must be a hex colour")
        colours[key] = value.strip()
    missing = [key for key in _CORE_COLOURS if key not in colours]
    if missing:
        raise ScaffoldError("colours need ink, paper, accent, and line")
    return colours


def _fonts(raw: dict[str, Any]) -> dict[str, str]:
    fonts: dict[str, str] = {}
    for key in _CORE_FONTS:
        value = raw.get(key)
        if not isinstance(value, str) or _FONT.fullmatch(value.strip()) is None:
            raise ScaffoldError(f"font {key} must be a plain family name")
        fonts[key] = value.strip()
    return fonts


def _logo(value: Any) -> str | None:
    if value is None or value == "":
        return None
    if not isinstance(value, str) or _LOGO.fullmatch(value.strip()) is None:
        raise ScaffoldError("logo_url must be an https address")
    return value.strip()


def _tenant(tenant_id: str) -> str:
    if not isinstance(tenant_id, str) or _TENANT.fullmatch(tenant_id) is None:
        raise ScaffoldError("tenant_id is not a safe directory name")
    return tenant_id


def _label(page: str) -> str:
    if page in _LABELS:
        return _LABELS[page]
    return " ".join(part.capitalize() for part in page.split("-"))


def _href(page: str) -> str:
    if page == "home":
        return "/"
    return f"/{page}"


def _jsx_text(value: str) -> str:
    return value.replace("&", "&amp;").replace("<", "&lt;").replace("{", "&#123;")


def render_site(brief: dict[str, Any]) -> str:
    rows = ",\n".join(
        f"    {{ href: {json.dumps(_href(page))}, label: {json.dumps(_label(page))} }}"
        for page in brief["pages"]
    )
    logo = "null" if brief["logo_url"] is None else json.dumps(brief["logo_url"])
    return (
        "export type PageLink = {\n"
        "  href: string;\n"
        "  label: string;\n"
        "};\n\n"
        "export const site: {\n"
        "  name: string;\n"
        "  locale: string;\n"
        "  logoUrl: string | null;\n"
        "  pages: PageLink[];\n"
        "} = {\n"
        f"  name: {json.dumps(brief['name'])},\n"
        f"  locale: {json.dumps(brief['locale'])},\n"
        f"  logoUrl: {logo},\n"
        "  pages: [\n"
        f"{rows},\n"
        "  ],\n"
        "};\n"
    )


def render_tokens(brief: dict[str, Any]) -> str:
    lines = [":root {"]
    for key in sorted(brief["colours"]):
        lines.append(f"  --colour-{key}: {brief['colours'][key]};")
    lines.append(f"  --font-body: \"{brief['fonts']['body']}\", sans-serif;")
    lines.append(f"  --font-heading: \"{brief['fonts']['heading']}\", sans-serif;")
    lines.append("}")
    lines.append("")
    return "\n".join(lines)


def render_tailwind(colours: dict[str, str]) -> str:
    color_lines = "\n".join(
        f'        "{key}": "var(--colour-{key})",' for key in sorted(colours)
    )
    return (
        'import type { Config } from "tailwindcss";\n\n'
        "const config: Config = {\n"
        '  content: ["./app/**/*.{ts,tsx}", "./lib/**/*.{ts,tsx}"],\n'
        "  theme: {\n"
        "    extend: {\n"
        "      colors: {\n"
        f"{color_lines}\n"
        "      },\n"
        "      fontFamily: {\n"
        '        heading: "var(--font-heading)",\n'
        '        body: "var(--font-body)",\n'
        "      },\n"
        "    },\n"
        "  },\n"
        "  plugins: [],\n"
        "};\n\n"
        "export default config;\n"
    )


def render_extra_page(label: str, copy: str | None = None) -> str:
    safe = _jsx_text(label)
    body = "" if copy is None else f'      <p className="mt-3">{_jsx_text(copy)}</p>\n'
    return (
        "export default function Page() {\n"
        "  return (\n"
        "    <section>\n"
        f'      <h1 className="font-heading text-3xl">{safe}</h1>\n'
        f"{body}"
        "    </section>\n"
        "  );\n"
        "}\n"
    )


def _rename_package(project: Path, slug: str) -> None:
    old = '"name": "next-site"'
    new = f'"name": "{slug}"'
    for name in ("package.json", "package-lock.json"):
        path = project / name
        text = path.read_text(encoding="utf-8")
        count = text.count(old)
        if count == 0 and slug == "next-site":
            continue
        if count == 0:
            raise ScaffoldError(f"{name} is missing the template name")
        path.write_text(text.replace(old, new), encoding="utf-8")


def write_project(brief: dict[str, Any], dest: Path, *, tenant: str = "") -> None:
    """Copy the template and apply this brief. dest must not already exist."""
    shutil.copytree(
        template_dir(),
        dest,
        ignore=shutil.ignore_patterns(
            "node_modules",
            ".next",
            "playwright-report",
            "test-results",
            ".lighthouseci",
            ".open-next",
            ".wrangler",
            "out",
            "tsconfig.tsbuildinfo",
            "quality-secrets.fixture",
            ".quality-checks.json",
            ".k6-check.json",
        ),
    )
    (dest / "lib" / "site.ts").write_text(render_site(brief), encoding="utf-8")
    (dest / "app" / "tokens.css").write_text(render_tokens(brief), encoding="utf-8")
    extra = set(brief["colours"]) - set(_CORE_COLOURS)
    if extra:
        (dest / "tailwind.config.ts").write_text(render_tailwind(brief["colours"]), encoding="utf-8")
    site_id = hashlib.sha256(f"{tenant}/{brief['slug']}".encode()).hexdigest()
    (dest / "lib/enquiry-site.json").write_text('{ "id": "' + site_id + '" }\n')
    # The client's own Cloudflare Worker and D1 database take the site's name (63 characters at most).
    worker = brief["slug"][:63].rstrip("-") or "site"
    config = dest / "wrangler.jsonc"
    config.write_text(config.read_text(encoding="utf-8").replace("next-site", worker), encoding="utf-8")
    _rename_package(dest, brief["slug"])
    keep = set(brief["pages"])
    if "about" not in keep:
        shutil.rmtree(dest / "app" / "about", ignore_errors=True)
    if "privacy" not in keep:
        shutil.rmtree(dest / "app" / "privacy", ignore_errors=True)
    if "quote" not in keep:
        shutil.rmtree(dest / "app" / "quote", ignore_errors=True)
        shutil.rmtree(dest / "app" / "api" / "quote", ignore_errors=True)
        (dest / "e2e" / "quote.spec.ts").unlink(missing_ok=True)
        (dest / "tests" / "quote.test.ts").unlink(missing_ok=True)
        (dest / "lib" / "quote-store.ts").unlink(missing_ok=True)
    if "contact" not in keep:
        shutil.rmtree(dest / "app" / "contact", ignore_errors=True)
        shutil.rmtree(dest / "app" / "api" / "contact", ignore_errors=True)
        if not (dest / "app" / "api").exists() or not any((dest / "app" / "api").iterdir()):
            shutil.rmtree(dest / "app" / "api", ignore_errors=True)
        # The contact spec opens /contact and the contact-states test imports the page's
        # delivery states. A site without that page must not ship either.
        (dest / "e2e" / "contact.spec.ts").unlink(missing_ok=True)
        (dest / "tests" / "contact-states.test.ts").unlink(missing_ok=True)
        (dest / "tests" / "contact-store.test.ts").unlink(missing_ok=True)
        (dest / "lib" / "contact-store.ts").unlink(missing_ok=True)
    for page in brief["pages"]:
        copy = brief.get("resolved_copy", {}).get(page)
        if page in _OPTIONAL_PAGES:
            if copy is not None:
                raise ScaffoldError(f"Page {page} has fixed wording; it takes no copy")
            continue
        if page in _STANDARD_PAGES:
            if copy is not None:
                file = dest / "app" / ("page.tsx" if page == "home" else page + "/page.tsx")
                if not file.is_file():
                    raise ScaffoldError(f"Copy for page {page} requires tisan.build; the scaffold template has no page file")
                source = file.read_text(encoding="utf-8")
                body = '<p className="mt-3">' + _jsx_text(copy) + '</p>'
                if re.search(r'<p className="mt-3">.*?</p>', source, re.DOTALL):
                    source = re.sub(r'<p className="mt-3">.*?</p>', lambda _, body=body: body, source, count=1, flags=re.DOTALL)
                else:
                    source = source.replace('</h1>', '</h1>\n      ' + body, 1)
                file.write_text(source, encoding="utf-8")
            continue
        folder = dest / "app" / page
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "page.tsx").write_text(render_extra_page(_label(page), copy), encoding="utf-8")


def project_files(project: Path) -> list[str]:
    found: list[str] = []
    for path in project.rglob("*"):
        if not path.is_file():
            continue
        rel = path.relative_to(project)
        if any(part in _SKIP_DIRS for part in rel.parts):
            continue
        if rel.name == "tsconfig.tsbuildinfo":
            continue
        found.append(rel.as_posix())
    return sorted(found)


def _data_root(explicit: Path | None) -> Path:
    try:
        return durable_root(explicit)
    except OSError:
        raise ScaffoldError("invalid stored build") from None


def _next_build_number(folder: Path) -> int:
    """Reserve a durable number across room jobs, including failed builds."""
    folder.mkdir(parents=True, exist_ok=True)
    reservations = folder / '.build-reservations'
    if reservations.is_symlink():
        raise ScaffoldError('invalid stored build')
    reservations.mkdir(exist_ok=True)
    highest = max((int(p.name) for p in reservations.iterdir() if p.name.isdigit()), default=0)
    for path in folder.iterdir():
        stem = path.name.removesuffix('.tar.gz').removesuffix('.json')
        if stem.isdigit() and path.name.endswith(('.tar.gz', '.json')):
            highest = max(highest, int(stem))
    number = highest + 1
    while True:
        try:
            descriptor = os.open(reservations / str(number), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        except FileExistsError:
            number += 1
            continue
        os.close(descriptor)
        directory = os.open(reservations, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
        return number


def pack(project: Path, archive: Path) -> list[str]:
    files = project_files(project)
    archive.parent.mkdir(parents=True, exist_ok=True)
    partial = archive.with_name(f".{archive.name}.partial")
    with tarfile.open(partial, "w:gz") as tar:
        for rel in files:
            tar.add(project / rel, arcname=rel, recursive=False)
    partial.replace(archive)
    return files


def _check_env() -> dict[str, str]:
    keep = ("PATH", "HOME", "LANG", "LC_ALL", "LC_CTYPE", "TMPDIR", "TEMP", "TMP", "USER", "LOGNAME")
    env = {key: value for key, value in os.environ.items() if key in keep or key.startswith("NODE_")}
    env["NEXT_TELEMETRY_DISABLED"] = "1"
    env["PLAYWRIGHT_SKIP_BROWSER_DOWNLOAD"] = "1"
    env["CI"] = "1"
    if os.environ.get("PLAYWRIGHT_BROWSERS_PATH"):
        env["PLAYWRIGHT_BROWSERS_PATH"] = os.environ["PLAYWRIGHT_BROWSERS_PATH"]
    env["NPM_CONFIG_UPDATE_NOTIFIER"] = "false"
    cache = os.environ.get("TISAN_NPM_CACHE", "").strip()
    if not cache:
        cache = str(Path(tempfile.gettempdir()) / "tisan-npm-cache")
    Path(cache).mkdir(parents=True, exist_ok=True)
    env["NPM_CONFIG_CACHE"] = cache
    return env


def _npm_ci_args() -> list[str]:
    args = ["npm", "ci", "--no-audit", "--no-fund", "--include=dev", "--ignore-scripts"]
    cache = os.environ.get("TISAN_NPM_CACHE", "").strip() or str(Path(tempfile.gettempdir()) / "tisan-npm-cache")
    args.extend(["--cache", cache])
    offline = os.environ.get("TISAN_NPM_OFFLINE", "").strip().lower()
    if offline in {"1", "true", "yes"}:
        args.append("--offline")
    return args


def _command(name: str) -> list[str]:
    if name == "npm ci":
        return _npm_ci_args()
    return name.split()


async def _run(args: list[str], cwd: Path, env: dict[str, str], timeout: int) -> tuple[int, str]:
    try:
        proc = await asyncio.create_subprocess_exec(
            *args,
            cwd=cwd,
            env=env,
            start_new_session=True,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
        )
    except FileNotFoundError:
        return 127, f"{args[0]} is not installed"
    try:
        out, _ = await asyncio.wait_for(proc.communicate(), timeout)
    except (TimeoutError, asyncio.CancelledError) as exc:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        await proc.wait()
        if isinstance(exc, asyncio.CancelledError):
            raise
        return 124, "timed out"
    text = (out or b"").decode("utf-8", "replace")
    return proc.returncode if proc.returncode is not None else 1, text


def _short(text: str) -> str:
    flat = " ".join(text.split())
    if len(flat) > 500:
        return flat[-500:]
    return flat


def _quality_results(checks: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Use the existing card's result rows; never introduce a page or UI label."""
    return [{"name": c["name"], "ok": c["ok"], "summary": c.get("summary", "")}
            for c in checks if c["name"] in {"accessibility", "lighthouse", "links", "secrets", "k6", "radix.repo"}]


async def _secret_check(project: Path, tenant_id: str | None, tank: Any = None) -> dict[str, Any]:
    check: dict[str, Any] = {"name": "secrets", "ok": False, "findings": []}
    if not tenant_id:
        return {**check, "summary": "scan.secrets requires the build tenant"}
    files = []
    for name in project_files(project):
        path = project / name
        try:
            text = path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            continue  # The existing scanner accepts text, not binary assets.
        if len(text.encode("utf-8")) > 1_000_000:
            return {**check, "summary": "scan.secrets input exceeds the file limit", "file": name}
        for line, value in enumerate(text.splitlines(), 1):
            if len(value) > 5000:  # scan.secrets deliberately skips longer lines.
                return {**check, "findings": [{"file": name, "line": line, "rule": "scan-input-limit"}],
                        "summary": f"{name}:{line} exceeds scan.secrets line coverage"}
        files.append({"path": name, "text": text})
    if not files:
        return {**check, "summary": "no generated text files were scanned"}
    try:
        async def scan(client: Any) -> dict[str, Any]:
            report = await asyncio.wait_for(client.approved_skill(tenant_id, "scan.secrets", {"files": files}), timeout=60)
            if report is None:
                return {**check, "pending_approval": True,
                        "summary": "scan.secrets has no approved version; founder approval is required in /skala"}
            if (not isinstance(report, dict) or not isinstance(report.get("critical"), int)
                    or report["critical"] < 0 or report.get("leaked") is True
                    or any(not isinstance(report.get(k), str) for k in ("file", "rule"))
                    or not isinstance(report.get("line"), int)):
                return {**check, "summary": "scan.secrets returned an incomplete report"}
            # Return only scanner locations. Never propagate payloads, values or raw errors.
            finding = {k: report[k] for k in ("file", "line", "rule")}
            found = bool(report["critical"] or report["file"] or report["rule"])
            return {**check, "ok": not found, "checked_files": len(files),
                    "findings": [finding] if found else [],
                    "summary": (f'{finding["file"]}:{finding["line"]} {finding["rule"]}' if found
                                else f"{len(files)} generated text files; no findings")}
        if tank is not None:
            return await scan(tank)
        import httpx
        from chassis.tank import TankClient
        async with httpx.AsyncClient(timeout=60, trust_env=False, follow_redirects=False) as http:
            client = TankClient(os.environ.get("TANK_URL", "http://tank:8000"), os.environ.get("TANK_KEY", ""), "tisan", http)
            return await scan(client)
    except Exception:  # noqa: BLE001 - Fail closed without exposing upstream scanner values.
        return {**check, "summary": "scan.secrets is unavailable or is not shared with Tisan; no clean result was recorded"}


async def _quality_checks(project: Path, env: dict[str, str], tenant_id: str | None, tank: Any) -> list[dict[str, Any]]:
    # Finish the Tank scan before the browser runner reaches its final k6 stage.
    secrets = await _secret_check(project, tenant_id, tank)
    report_file = project / ".quality-checks.json"
    report_file.unlink(missing_ok=True)
    code, _ = await _run(["node", "scripts/quality-check.cjs"], project, env, 360)
    try:
        reports = json.loads(report_file.read_text(encoding="utf-8"))
        if (not isinstance(reports, list) or [c.get("name") for c in reports] != ["accessibility", "lighthouse", "links", "k6"]
                or any(type(c.get("ok")) is not bool for c in reports)):
            raise ValueError
        if code not in (0, 1) or (code == 1 and all(c["ok"] for c in reports)):
            raise ValueError
    except (OSError, ValueError, TypeError, AttributeError):
        reports = [{"name": name, "ok": False, "summary": "local browser checks unavailable"}
                   for name in ("accessibility", "lighthouse", "links", "k6")]
    finally:
        report_file.unlink(missing_ok=True)
    for check in reports:
        if check["name"] == "accessibility" and "summary" not in check:
            check["summary"] = "; ".join(f'{v["page"]} {v.get("width", "")} {v["rule"]} {v["element"]}'
                                          for v in check.get("violations", [])) or "desktop and mobile pages; no serious or critical violations"
        elif check["name"] == "lighthouse" and "summary" not in check:
            check["summary"] = "; ".join(row["page"] + " " + json.dumps(row["scores"], sort_keys=True)
                                          for row in check.get("scores", [])) or "Lighthouse returned no scores"
        elif check["name"] == "links" and "summary" not in check:
            check["summary"] = "; ".join(f'{v["page"]}: {v["url"]} answered {v["status"]}'
                                          for v in check.get("failures", [])) or f'{len(check.get("checked", []))} local links/assets answered 200; external links were not fetched'
    reports.insert(3, secrets)
    return reports


async def run_checks(project: Path, *, tenant_id: str | None = None, tank: Any = None) -> tuple[list[dict[str, Any]], str]:
    env = _check_env()
    checks: list[dict[str, Any]] = []
    code, output = await _run(_command("npm ci"), project, env, 240)
    checks.append({"name": "npm ci", "ok": code == 0})
    if code != 0:
        return checks, _short(output) or "npm ci failed"
    # Generated files are formatted with the project's Prettier before lint.
    code, output = await _run(["npm", "run", "format"], project, env, 120)
    if code != 0:
        checks.append({"name": "npm run lint", "ok": False})
        return checks, _short(output) or "could not format the project"
    for name, timeout in _CHECKS[1:]:
        code, output = await _run(_command(name), project, env, timeout)
        checks.append({"name": name, "ok": code == 0})
        if code != 0:
            return checks, _short(output) or f"{name} failed"
    checks.extend(await _quality_checks(project, env, tenant_id, tank))
    failed = [c["name"] for c in checks if not c["ok"]]
    return checks, ("Failed checks: " + ", ".join(failed) if failed else "")


def _manifest(
    brief: dict[str, Any],
    *,
    files: list[str],
    checks: list[dict[str, Any]],
    detail: str,
    archive: str,
    build: int,
) -> dict[str, Any]:
    ok = bool(checks) and all(item["ok"] for item in checks) and detail == ""
    return {
        "ok": ok,
        "name": brief["name"],
        "slug": brief["slug"],
        "locale": brief["locale"],
        "archive": archive,
        "build": build,
        "files": files,
        "token_set": {
            "colours": {key: brief["colours"][key] for key in sorted(brief["colours"])},
            "fonts": {"body": brief["fonts"]["body"], "heading": brief["fonts"]["heading"]},
            "logo_url": brief["logo_url"],
        },
        "checks": checks,
        "results": _quality_results(checks),
        "detail": detail,
    }


def select_visual_frames(reading: dict[str, Any], node_id: str, page: str) -> list[dict[str, Any]]:
    """Select the requested frame and its page's measured responsive counterparts."""
    frames = reading.get("visual", [])
    if not isinstance(frames, list):
        raise ScaffoldError("frame data incomplete")
    frames = [frame for frame in frames if isinstance(frame, dict)]
    requested = [frame for frame in frames if frame.get("frameId") == node_id]
    if len(requested) > 1:
        raise ScaffoldError("frame data incomplete")
    source_page = requested[0].get("page") if requested else page
    if not isinstance(source_page, str) or not source_page.startswith("/"):
        raise ScaffoldError("frame data incomplete")
    selected = [frame for frame in frames if frame.get("page") == source_page
                and frame.get("width") in (375, 1440)]
    for width in (375, 1440):
        if sum(frame.get("width") == width for frame in selected) > 1:
            raise ScaffoldError("frame data incomplete")
    return [{**frame, "page": page} for frame in selected]


async def _resolve_copy(brief: dict[str, Any], tenant: str) -> None:
    """Resolve references through Tank; the brief cannot supply its own body text."""
    if not brief.get("copies"):
        return
    import httpx
    try:
        from agents.tisan import upstream
    except ModuleNotFoundError:
        import upstream
    key = os.environ.get("TANK_KEY", "")
    if not key:
        raise ScaffoldError("Writing record unavailable")
    resolved = {}
    async with httpx.AsyncClient(timeout=30, follow_redirects=False, trust_env=False) as client:
        for page, write_id in brief["copies"].items():
            try:
                response = await upstream.get(client, os.environ.get('TANK_URL', 'http://tank:8000').rstrip('/') + "/v1/trigger/copy/" + write_id,
                    params={"tenant_id": tenant}, headers={"X-Tank-Key": key,
                    "X-Tervory-Tenant": tenant, "X-Tervory-Home-Region": os.environ.get("TANK_REGION", "us-east")})
                response.raise_for_status()
                data = response.json()
                text = data["text"]
                if (data["tenant_id"] != tenant or data["write_id"] != write_id
                        or not isinstance(text, str) or not text.strip() or len(text) > 20000):
                    raise ValueError
            except (httpx.HTTPError, ValueError, KeyError, TypeError):
                raise ScaffoldError("Writing record unavailable") from None
            resolved[page] = text
    brief["resolved_copy"] = resolved


def attach_visual_frames(payload: dict, project: Path, root: Path, tenant: str, brief: dict) -> None:
    if 'figma' not in payload:
        return
    source = payload['figma']
    if not isinstance(source, dict):
        raise ScaffoldError("frame data incomplete")
    file_key, node_id = source.get("file_key", ""), source.get("node_id", "")
    if (not isinstance(file_key, str) or not isinstance(node_id, str)
            or not re.fullmatch(r"[A-Za-z0-9]{22,128}", file_key) or not re.fullmatch(r"\d+:\d+", node_id)):
        raise ScaffoldError("frame data incomplete")
    reading_path = root / "readings" / tenant / file_key / (node_id.replace(":", "-") + ".json")
    try:
        if not reading_path.resolve().is_relative_to(root.resolve() / "readings" / tenant):
            raise ScaffoldError("frame data incomplete")
        reading = json.loads(reading_path.read_text())
    except (OSError, ValueError):
        raise ScaffoldError("frame data incomplete") from None
    # Validation is performed by the browser gate, against the saved evidence.
    # Empty/incomplete measurements cause that gate to fail; never derive a baseline from the page.
    visual_dir = project / "visual"
    visual_dir.mkdir(exist_ok=True)
    target_page = source.get("page", "home")
    if target_page not in brief["pages"]:
        raise ScaffoldError("frame data incomplete")
    target_path = "/" if target_page == "home" else f"/{target_page}"
    measurements = select_visual_frames(reading, node_id, target_path)
    (visual_dir / "frames.json").write_text(json.dumps(measurements))


async def execute(
    payload: dict[str, Any],
    tenant_id: str,
    *,
    data_root: Path | None = None,
    run_checks_now: bool = True,
) -> dict[str, Any]:
    """Write the tarball for this tenant and, by default, run the checks first."""
    brief = validate(payload)
    tenant = _tenant(str(tenant_id))
    await _resolve_copy(brief, tenant)
    root = _data_root(data_root)
    builds = (root / "builds").resolve()
    folder = tenant_folder(root, "builds", tenant, brief["slug"])
    if builds not in folder.resolve().parents:
        raise ScaffoldError("refusing to write outside this tenant's builds")
    number = _next_build_number(folder)
    with tempfile.TemporaryDirectory(prefix="tisan-") as tmp:
        project = Path(tmp) / "project"
        write_project(brief, project, tenant=tenant)
        attach_visual_frames(payload, project, root, tenant, brief)
        if run_checks_now:
            checks, detail = await run_checks(project, tenant_id=tenant)
        else:
            checks, detail = [], "checks not run"
        # Next adds a reference to .next during build. That folder is not part of the project we keep.
        env_dts = project / "next-env.d.ts"
        if env_dts.is_file():
            generated = '/// <reference path="./.next/types/routes.d.ts" />\n'
            env_dts.write_text(env_dts.read_text(encoding="utf-8").replace(generated, "", 1), encoding="utf-8")
        if payload.get("figma") and checks and all(item["ok"] for item in checks) and not detail:
            import importlib.util
            spec = importlib.util.spec_from_file_location("tisan_review_store", Path(__file__).with_name("review_store.py"))
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
            module.save(root, project, tenant, brief["slug"], number, payload["figma"])
        files = pack(project, folder / f"{number}.tar.gz")
    manifest = _manifest(
        brief,
        files=files,
        checks=checks,
        detail=detail,
        archive=str(folder / f"{number}.tar.gz"),
        build=number,
    )
    atomic_json(folder / f"{number}.json", manifest)
    return manifest
