"""Static tracking metadata only. Never execute JavaScript or retain page text."""
from __future__ import annotations

import html
import json
import math
import re
from html.parser import HTMLParser
from urllib.parse import urljoin, urlsplit

TOKEN = re.compile(r'''(?P<comment>//[^\n]*|/\*[\s\S]*?\*/)|(?P<string>"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*')|(?P<number>-?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?)|(?P<word>[A-Za-z_$][\w$]*)|(?P<punct>[^\s])''')
ID_PATTERNS = {"gtm_ids": r"(?<![\w-])GTM-[A-Z0-9]+(?![\w-])", "ga4_ids": r"(?<![\w-])G-[A-Z0-9]+(?![\w-])", "ads_ids": r"(?<![\w-])AW-\d+(?![\w-])"}
PLATFORMS = {
    "Meta": (r"\bfbq\s*\(|connect\.facebook\.net|facebook\.com/tr", r"\bfbq\s*\(\s*['\"]init['\"]\s*,\s*['\"](\d+)['\"]"),
    "TikTok": (r"\bttq\s*\.|analytics\.tiktok\.com", r"\bttq\s*\.\s*load\s*\(\s*['\"]([A-Za-z0-9_-]+)['\"]"),
    "LinkedIn": (r"_linkedin_partner_id|snap\.licdn\.com|linkedin\.com/insight", r"_linkedin_partner_id\s*=\s*['\"]?(\d+)"),
    "Microsoft UET": (r"bat\.bing\.com|\bUET\s*\(|\buetq\b|__baut", r"(?:['\"]?ti['\"]?\s*:\s*['\"]?|bat\.bing\.com/action/\d+\?ti=)(\d+)"),
    "Hotjar": (r"hotjar\.com|_hjSettings|\bhjid\b", r"['\"]?hjid['\"]?\s*:\s*['\"]?(\d+)"),
    "Microsoft Clarity": (r"clarity\.ms/tag/|\bclarity\s*\(", r"clarity\.ms/tag/([A-Za-z0-9]+)"),
    "Pinterest": (r"\bpintrk\s*\(|s\.pinimg\.com/ct", r"\bpintrk\s*\(\s*['\"]load['\"]\s*,\s*['\"](\d+)['\"]"),
    "Snapchat": (r"\bsnaptr\s*\(|sc-static\.net/scevent", r"\bsnaptr\s*\(\s*['\"]init['\"]\s*,\s*['\"]([A-Za-z0-9-]+)['\"]"),
}
GOOGLE = ("googletagmanager.com", "google.com", "google-analytics.com", "gstatic.com", "googleadservices.com", "doubleclick.net")


def unique(items):
    return list(dict.fromkeys(items))


def unquote(text):
    # JS string escapes, including GTM's escaped custom HTML. No eval/literal_eval.
    if text.startswith('"'):
        try:
            return json.loads(text)
        except ValueError:
            pass
    escapes = {"n": "\n", "r": "\r", "t": "\t", "b": "\b", "f": "\f", "v": "\v"}
    def decode(match):
        value = match[1]
        if re.fullmatch(r"u[0-9a-fA-F]{4}|x[0-9a-fA-F]{2}", value):
            return chr(int(value[1:], 16))
        return escapes.get(value, value)
    return re.sub(r"\\(u[0-9a-fA-F]{4}|x[0-9a-fA-F]{2}|[\s\S])", decode, text[1:-1])


def tokenize(source):
    return [(m.lastgroup, unquote(m[0]) if m.lastgroup == "string" else m[0], m.start())
            for m in TOKEN.finditer(source) if m.lastgroup != "comment"]


class TokenSpan:
    """A view prevents deeply nested public objects from copying quadratic data."""
    def __init__(self, tokens, begin, end, pairs):
        self.tokens, self.begin, self.end, self.pairs = tokens, begin, end, pairs

    def __len__(self):
        return self.end - self.begin

    def __getitem__(self, index):
        if not 0 <= index < len(self):
            raise IndexError(index)
        return self.tokens[self.begin + index]

    def strings(self):
        if len(self) == 1 and self[0][0] == "string":
            yield self[0][1]
        elif len(self) > 1 and self[0][:2] == ("punct", "["):
            index = self.begin + 1
            while index < self.end - 1:
                if self.tokens[index][0] == "string":
                    yield self.tokens[index][1]
                index = self.pairs.get(index, index) + 1


def variable_reference(tokens):
    if not tokens or tokens[0][0] != "word" or tokens[0][1] in {"null", "true", "false"}:
        return False
    index = 1
    while index < len(tokens):
        if tokens[index][1] == "." and index + 1 < len(tokens) and tokens[index + 1][0] == "word":
            index += 2
        elif (tokens[index][1] == "[" and index + 2 < len(tokens) and
              tokens[index + 1][0] in {"word", "string", "number"} and tokens[index + 2][1] == "]"):
            index += 3
        else:
            return False
    return True


def objects(tokens):
    """Visit each object's direct properties, respecting nested arrays and objects."""
    stack, ends = [], {}
    for index, (kind, value, _) in enumerate(tokens):
        if kind != "punct":
            continue
        if value in "{[(":
            stack.append((index, value))
        elif value in "}])" and stack and stack[-1][1] == {"}": "{", "]": "[", ")": "("}[value]:
            ends[stack.pop()[0]] = index
    for start, end in sorted(ends.items()):
        if tokens[start][1] != "{":
            continue
        fields, index = {}, start + 1
        while index + 1 < end:
            if tokens[index][0] in {"word", "string"} and tokens[index + 1][1] == ":":
                key, begin = tokens[index][1], index + 2
                index = begin
                while index < end and tokens[index][1] != ",":
                    index = ends[index] + 1 if index in ends else index + 1
                fields[key] = TokenSpan(tokens, begin, index, ends)
            else:
                index = ends[index] + 1 if index in ends else index + 1
            if index < end and tokens[index][1] == ",":
                index += 1
        yield start, fields


def scalar(tokens):
    if len(tokens) != 1:
        return None
    kind, value, _ = tokens[0]
    if kind == "string":
        return value
    if kind == "number":
        number = float(value)
        return int(number) if math.isfinite(number) and number.is_integer() else number if math.isfinite(number) else None
    return None


def safe_name(value):
    return value if isinstance(value, str) and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_.: -]*", value) else None


def value_status(tokens):
    value = scalar(tokens)
    if isinstance(value, str) and re.fullmatch(r"-?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?", value):
        value = float(value)
    if isinstance(value, (int, float)) and math.isfinite(value):
        return value, "placeholder" if value in (0, 1) else "literal"
    # GTM macro arrays, template variables and bare variable identifiers are placeholders.
    reference = variable_reference(tokens)
    variable = (isinstance(value, str) and bool(re.search(r"\{\{.*?\}\}", value))) or (
        tokens and (reference or
                    len(tokens) > 1 and tokens[0][1] == "[" and tokens[1][1] in {"macro", "template"}))
    return None, "placeholder" if variable else "dynamic"


def conversions(fields):
    pairs = []
    ident, label = scalar(fields.get("vtp_conversionId", [])), scalar(fields.get("vtp_conversionLabel", []))
    ident = str(ident).removeprefix("AW-")
    if re.fullmatch(r"\d+", ident) and isinstance(label, str) and re.fullmatch(r"[A-Za-z0-9_-]+", label):
        pairs.append(("AW-" + ident, label))
    if "send_to" in fields:
        for value in fields["send_to"].strings():
            pairs.extend(re.findall(r"(?<![\w-])(AW-\d+)/([A-Za-z0-9_-]+)(?![\w-])", value))
    value, status = value_status(fields.get("vtp_conversionValue", fields.get("value", [])))
    currency = scalar(fields.get("vtp_currencyCode", fields.get("currency", [])))
    currency = currency.upper() if isinstance(currency, str) and re.fullmatch(r"[A-Za-z]{3}", currency) else None
    return [{"conversion_id": ident, "label": label, "value": value, "currency": currency, "value_status": status}
            for ident, label in unique(pairs)]


class Scripts(HTMLParser):
    def __init__(self):
        super().__init__()
        self.sources, self.inline, self.in_script = [], [], False
    def handle_starttag(self, tag, attrs):
        if tag.lower() == "script":
            self.in_script = True
            self.sources.extend(value for key, value in attrs if key == "src" and value)

    def handle_endtag(self, tag):
        if tag.lower() == "script":
            self.in_script = False
    def handle_data(self, data):
        if self.in_script:
            self.inline.append(data)


def server_side(homepage, url):
    parser = Scripts()
    parser.feed(homepage)
    # Also recognise the standard dynamically created GTM script loader.
    inline = "\n".join(parser.inline)
    sources = parser.sources + re.findall(r'''(?:https?:)?//[^\s'"<>]+/gtm\.js(?:\?[^\s'"<>]*)?''', inline)
    sources.extend(unquote(match[1]) for match in re.finditer(r'''\.src\s*=\s*("(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*')''', inline))
    found = []
    for source in sources:
        try:
            parsed = urlsplit(urljoin(url, html.unescape(source)))
        except ValueError:
            continue  # Malformed public markup is not a tagging observation.
        if parsed.path.endswith("/gtm.js") and parsed.hostname:
            host = parsed.hostname.lower().rstrip(".")
            found.append(not any(host == google or host.endswith("." + google) for google in GOOGLE))
    return True if any(found) else False if found else "unknown"


def fingerprint(domain, homepage, containers=(), *, checked_at, homepage_url=None):
    result = {"domain": domain, "checked_at": checked_at, "gtm_ids": [], "ga4_ids": [], "ads_ids": [],
              "ads": [], "events": [], "platforms": [], "platform_ids": {},
              "server_side": server_side(homepage, homepage_url or "https://" + domain + "/"), "notes": []}
    # Custom HTML is a static quoted string within the GTM tag, never executed.
    sources = [homepage, *containers]
    pairs = {}
    for source in sources:
        tokens = tokenize(source)
        fields_in_order = list(objects(tokens))
        custom_html = [scalar(fields["vtp_html"]) for _, fields in fields_in_order if "vtp_html" in fields]
        expanded = source + "\n" + "\n".join(x for x in custom_html if isinstance(x, str))
        for key, pattern in ID_PATTERNS.items():
            result[key] = unique([*result[key], *re.findall(pattern, expanded)])
        for name, (presence, ids) in PLATFORMS.items():
            if re.search(presence, expanded, re.I):
                result["platforms"] = unique([*result["platforms"], name])
                result["platform_ids"][name] = unique([*result["platform_ids"].get(name, []), *re.findall(ids, expanded, re.I)])
        # Decode custom HTML inline so event order remains the source's encounter order.
        events = []
        for position, fields in fields_in_order:
            if event := safe_name(scalar(fields.get("vtp_eventName", []))):
                events.append((fields["vtp_eventName"][0][2], event))
            for ad in conversions(fields):
                key = (ad["conversion_id"], ad["label"])
                if key not in pairs:
                    pairs[key] = ad
                elif pairs[key] != ad:
                    if pairs[key]["value_status"] == "dynamic" and pairs[key]["value"] is None:
                        pairs[key] = ad
                    elif ad["value_status"] != "dynamic":
                        result["notes"].append("Conflicting conversion values for " + "/".join(key) + "; first observed value retained.")
            if "vtp_html" in fields and isinstance(scalar(fields["vtp_html"]), str):
                nested = fingerprint(domain, scalar(fields["vtp_html"]), checked_at=checked_at)
                events.extend((fields["vtp_html"][0][2], event) for event in nested["events"])
                for ad in nested["ads"]:
                    pairs.setdefault((ad["conversion_id"], ad["label"]), ad)
        for index, token in enumerate(tokens[:-4]):
            if (token[:2] == ("word", "gtag") and tokens[index + 1][1] == "(" and
                    tokens[index + 2][:2] == ("string", "event") and tokens[index + 3][1] == "," and
                    tokens[index + 4][0] == "string"):
                if event := safe_name(tokens[index + 4][1]):
                    events.append((tokens[index + 4][2], event))
        result["events"] = unique([*result["events"], *(event for _, event in sorted(events, key=lambda x: x[0]))])
    result["ads"] = list(pairs.values())
    result["ads_ids"] = unique([*result["ads_ids"], *(ad["conversion_id"] for ad in result["ads"])])
    if result["gtm_ids"]:
        result["platforms"].insert(0, "Google Tag Manager")
    if result["ga4_ids"]:
        result["platforms"].append("Google Analytics 4")
    if result["ads_ids"] or result["ads"]:
        result["platforms"].append("Google Ads")
    result["platforms"] = unique(result["platforms"])
    result["notes"] = unique(result["notes"])
    return result


def changes(previous, current):
    output = {"events_added": [], "events_removed": [], "platforms_added": [], "platforms_removed": [], "values_changed": []}
    if previous is None:
        return output
    for key in ("events", "platforms"):
        output[key + "_added"] = [item for item in current[key] if item not in previous[key]]
        output[key + "_removed"] = [item for item in previous[key] if item not in current[key]]
    before = {(ad["conversion_id"], ad["label"]): ad for ad in previous["ads"]}
    after = {(ad["conversion_id"], ad["label"]): ad for ad in current["ads"]}
    for ident, label in unique([*before, *after]):
        left, right = before.get((ident, label)), after.get((ident, label))
        if left != right:
            output["values_changed"].append({"conversion_id": ident, "label": label, "before": left, "after": right})
    return output
