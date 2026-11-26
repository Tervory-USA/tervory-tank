"""tier0.summarize: Summarises a piece of text in at most three sentences, keeping names and numbers."""

import re

TEMPLATE = 'Summarise the following in at most three sentences. Keep every name and number that matters.\n\n{text}'


async def run(payload: dict, ctx) -> dict:
    text = str(payload.get("text", "")).strip()
    if not text:
        return {"text": "", "error": "empty input"}
    # Short, already bounded prose needs neither generation nor paraphrasing.
    # Only this conservative shape is reused; bullets and long clauses fall back.
    sentences = re.split(r'(?<=[.!?])\s+(?=[A-Z])', text)
    if len(text) <= 600 and '\n' not in text and len(sentences) <= 3 and all(len(s) <= 240 for s in sentences):
        return {"text": text}
    content = await ctx.model(
        [{"role": "user", "content": TEMPLATE.format(text=text)}],
        task_type="tier0.answer",
    )
    return {"text": content.strip()}
