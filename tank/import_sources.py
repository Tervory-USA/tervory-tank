import zipfile

import ijson
import import_chatgpt
import import_claude
import import_grok
from import_activity import Copilot, Gemini
from import_archive import ImportFormatError

ADAPTERS = (import_chatgpt, import_claude, Gemini, Copilot, import_grok)


def archive_for(path, source, wrapped):
    if zipfile.is_zipfile(path):
        return path
    with path.open("rb") as raw:
        header = raw.readline(4096)
    for adapter in ADAPTERS:
        if source not in {"auto", adapter.SOURCE}:
            continue
        detect_member = getattr(adapter, "standalone_member", None)
        if detect_member and (member := detect_member(header)):
            with zipfile.ZipFile(
                wrapped, "w", compression=zipfile.ZIP_DEFLATED
            ) as archive:
                archive.write(path, member)
            return wrapped
    raise ImportFormatError("Unrecognized export file")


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
