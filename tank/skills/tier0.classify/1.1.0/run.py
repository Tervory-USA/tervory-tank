"""tier0.classify: Classifies a request into the agent that should handle it: tier0, base, tiger, market_lab, radix, tisan or zenas. Label only."""

import re

LABELS = ("market_lab", "tier0", "base", "tiger", "radix", "tisan", "zenas")  # longest first so market_lab wins over base

# The model has to know what each name means. These are the Squad roles from the Build Pack.
TEMPLATE = """Choose one label: tier0 (quick question/draft/summary), base (records/enrichment), tiger (competitor/price monitoring), market_lab (market research/forecast), radix (security), tisan (build apps/sites), zenas (legal). Return only the label.
Request: {text}"""


def _label(raw: str) -> str:
    """Pull the first known label out of whatever the model said. Unknown -> tier0,
    because a wrong 'tier0' is cheap and visible; a wrong 'zenas' is not."""
    low = raw.lower().replace("-", "_")
    for lab in LABELS:
        if re.search(rf"\b{lab}\b", low):
            return lab
    return "tier0"


async def run(payload: dict, ctx) -> dict:
    text = str(payload.get("text", "")).strip()
    if not text:
        return {"text": "", "error": "empty input"}
    explicit = re.fullmatch(r"(market_lab|tier0|base|tiger|radix|tisan|zenas):\s*\S[\s\S]*", text, re.IGNORECASE)
    if explicit:
        label = explicit[1].lower()
        return {"text": label, "raw": label}
    # No output cap here: Haiku returned an empty string when capped at 16 tokens.
    # The route.request policy row already limits output to 64 tokens.
    raw = await ctx.model(
        [{"role": "user", "content": TEMPLATE.format(text=text)}],
        task_type="route.request",
    )
    return {"text": _label(raw), "raw": raw.strip()}
