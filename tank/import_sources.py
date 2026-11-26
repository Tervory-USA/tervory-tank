import ijson
import import_chatgpt
import import_claude
import import_grok
from import_activity import Copilot, Gemini
from import_archive import ImportFormatError

ADAPTERS = (import_chatgpt, import_claude, Gemini, Copilot, import_grok)


def adapter_for(archive, source):
    if source != "auto":
        for adapter in ADAPTERS:
            if adapter.SOURCE == source:
                return adapter
        raise ImportFormatError("Unknown export source")
    try:
        matches = [adapter for adapter in ADAPTERS if adapter.detect(archive)]
    except (ijson.JSONError, UnicodeError) as error:
        raise ImportFormatError("Invalid export JSON") from error
    if len(matches) != 1:
        raise ImportFormatError(
            "Cannot identify a single export source; specify --source"
        )
    return matches[0]
