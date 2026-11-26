from command import UrlArgs, authorized_actor, require_tool
from exchange_registry import Kind
from tiger_watch_commands import room


async def authorize(actor, mode):
    actor = await authorized_actor(actor)
    require_tool(actor, "tiger.watches")
    if mode == "import":
        for tool in (
            "tiger.watch.bulk",
            "tiger.watch.remove",
            "tiger.watch.resume",
            "tiger.watch.pause",
        ):
            require_tool(actor, tool)
    return actor


def validate(row):
    UrlArgs(url=row["url"])
    if len(row.get("label", "")) > 200 or len(row.get("engine", "")) > 80:
        raise ValueError("Invalid watch label or engine")


async def validate_remote(actor, values):
    await room(actor, "POST", "/exchange/watchlist/validate", body={"values": values})


async def records(actor):
    after = None
    while True:
        result = await room(
            actor, "POST", "/exchange/watchlist/page", body={"after": after}
        )
        page = result["watches"]
        if not page:
            return
        for watch in page:
            yield watch
        after = page[-1]["id"]


async def write(actor, job, number, entry, undo):
    body = {
        "import_id": str(job),
        "row_number": number,
        "undo": undo,
        "record_id": str(entry["record_id"]) if entry["record_id"] else None,
        "values": None if undo else entry["values"],
    }
    return (await room(actor, "POST", "/exchange/watchlist", body=body))["id"]


def registrations():
    fields = {
        "url": "string",
        "label": "string",
        "engine": "string",
        "every": "string",
        "threshold": "string",
        **dict.fromkeys(
            (
                "enabled",
                "alert_price",
                "alert_stock",
                "alert_new_product",
                "alert_below_cost",
                "alert_market_gap",
            ),
            "boolean",
        ),
    }
    yield Kind(
        "watch-targets",
        fields,
        frozenset({"url", "every"}),
        ("url",),
        False,
        frozenset({"csv", "json", "xlsx"}),
        authorize,
        records,
        validate,
        write,
        {"interval": "every", "page": "url"},
        frozenset({"url"}),
        validate_remote,
    )
