"""Engine rule 3: whose outputs may train Tervor, and whose may only judge.

Outputs from Anthropic, OpenAI, Google, xAI and Moonshot may judge (gold
consensus, DeepEval) but never become training rows. Our own data, DeepSeek
outputs and open-weight model outputs may train. A model-generated row whose
author cannot be classified is excluded (fail closed); public records and human
corrections carry a publisher or person, not a model, and stay unless they name
a barred provider.
"""
from __future__ import annotations

import re

BARRED = frozenset({'anthropic', 'openai', 'google', 'xai', 'moonshot'})
TRAINABLE = frozenset({'own', 'open-weight', 'deepseek'})
MODEL_KINDS = frozenset({'shadow', 'teacher'})

# Roster aliases (litellm/config.yaml). Open-weight checkpoints served by a host
# count as open-weight; Moonshot is barred however it is hosted (rule 3).
ALIASES = {
    **dict.fromkeys(('luna', 'sol', 'astra', 'sol-next', 'build-chatgpt'), 'openai'),
    **dict.fromkeys(('flash-lite', 'flash', 'argon', 'flash-lite-31'), 'google'),
    **dict.fromkeys(('grok', 'grok-top', 'grok-build', 'grok-46', 'grok-45'), 'xai'),
    **dict.fromkeys(('kimi', 'kimi-code', 'kimi-lite', 'kimi-open', 'kimi-open-small'), 'moonshot'),
    **dict.fromkeys(('haiku', 'sonnet', 'opus', 'fable'), 'anthropic'),
    **dict.fromkeys(('deepseek-flash', 'deepseek-pro'), 'deepseek'),
    **dict.fromkeys(('local', 'local-large', 'llama', 'llama-small', 'qwen', 'qwen-small', 'gemma',
                     'gemma-small', 'gpt-oss', 'gpt-oss-small', 'glm', 'glm-small', 'deepseek-open',
                     'deepseek-open-small'), 'open-weight'),
    **dict.fromkeys(('tervory', 'human', 'public-code', 'court-order', 'synthetic-fixture'), 'own'),
}
# Order matters: Moonshot first (its open checkpoints stay barred), then
# open-weight checkpoints whose publisher also sells a barred API.
PATTERNS = (
    ('moonshot', r'moonshot|kimi'),
    ('own', r'^(tervor-|skill:|tool:|code:)'),
    ('open-weight', r'gpt-oss|gemma|llama|qwen|glm|mistral|deepseek-ai/|zai-org/'),
    ('deepseek', r'deepseek'),
    ('anthropic', r'anthropic|claude'),
    ('openai', r'openai|chatgpt|\bgpt-|\bo[134]-'),
    ('google', r'google|gemini'),
    ('xai', r'\bxai\b|grok'),
)


def provider_of(name) -> str:
    """The training-rule class of a model, alias or data provider name."""
    text = str(name or '').strip().casefold()
    if not text:
        return 'unknown'
    if text in ALIASES:
        return ALIASES[text]
    for provider, pattern in PATTERNS:
        if re.search(pattern, text):
            return provider
    return 'unknown'


def trainable(kind: str, provider) -> bool:
    found = provider_of(provider)
    if found in BARRED:
        return False
    if kind in MODEL_KINDS:
        return found in TRAINABLE
    return True


def may_judge(provider) -> bool:
    """Every classified provider may judge; judging never creates training rows."""
    return provider_of(provider) != 'unknown'
