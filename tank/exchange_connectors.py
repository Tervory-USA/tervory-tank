"""Contact adapters for the vendors' REST APIs. Credentials stay inside the HTTP client."""

import re
from urllib.parse import urlsplit

from fastapi import HTTPException

FIELDS = {
    "hubspot": {
        "first_name": "firstname",
        "last_name": "lastname",
        "email": "email",
        "phone": "phone",
    },
    "salesforce": {
        "first_name": "FirstName",
        "last_name": "LastName",
        "email": "Email",
        "phone": "Phone",
    },
}
HUB = "/crm/v3/objects/contacts"
SF = "/services/data/v61.0"


def origin(vendor, host):
    if vendor == "hubspot" and host in (None, "api.hubapi.com"):
        return "https://api.hubapi.com"
    if vendor == "salesforce" and host:
        suffix = (
            ".sandbox.my.salesforce.com"
            if host.endswith(".sandbox.my.salesforce.com")
            else ".my.salesforce.com"
        )
        if host.endswith(suffix):
            label = host[: -len(suffix)]
            if (
                1 <= len(label) <= 63
                and label[0] != "-"
                and label[-1] != "-"
                and label.isascii()
                and all(c in "abcdefghijklmnopqrstuvwxyz0123456789-" for c in label)
            ):
                return "https://" + host
    raise ValueError("Invalid connector host")


def remote_id(vendor, value):
    pattern = (
        r"[0-9]+" if vendor == "hubspot" else r"003[A-Za-z0-9]{12}(?:[A-Za-z0-9]{3})?"
    )
    if not isinstance(value, str) or not re.fullmatch(pattern, value):
        raise ValueError("Invalid contact identifier")
    return value


async def response(client, method, path, **kwargs):
    result = await client.request(method, path, **kwargs)
    if not result.is_success:
        raise HTTPException(502, "Contact service refused the request")
    return result


async def contacts(client, vendor):
    fields = FIELDS[vendor]
    if vendor == "hubspot":
        path = HUB
        params = {"properties": ",".join(fields.values()), "limit": 100}
    else:
        path = SF + "/query"
        params = {
            "q": "SELECT Id," + ",".join(fields.values()) + " FROM Contact ORDER BY Id"
        }
    previous = None
    while True:
        page = (await response(client, "GET", path, params=params)).json()
        for row in page["results" if vendor == "hubspot" else "records"]:
            values = row["properties"] if vendor == "hubspot" else row
            ident = remote_id(vendor, row["id" if vendor == "hubspot" else "Id"])
            yield (
                ident,
                {
                    key: values[col]
                    for key, col in fields.items()
                    if values.get(col) is not None
                },
            )
        if vendor == "hubspot":
            cursor = page.get("paging", {}).get("next", {}).get("after")
            if cursor is None:
                return
            if not re.fullmatch(r"[0-9]+", str(cursor)):
                raise ValueError("Invalid paging cursor")
            params["after"] = cursor
        else:
            if page["done"] is True:
                return
            cursor = page["nextRecordsUrl"]
            if urlsplit(cursor).path != cursor or not re.fullmatch(
                SF.replace(".", r"\.") + r"/query/[A-Za-z0-9-]+", cursor
            ):
                raise ValueError("Invalid paging cursor")
            path, params = cursor, {}
        if cursor == previous:
            raise ValueError("Repeated paging cursor")
        previous = cursor


async def patch_contact(client, vendor, ident, changes):
    ident = remote_id(vendor, ident)
    values = {FIELDS[vendor][k]: v for k, v in changes.items()}
    if vendor == "hubspot":
        result = await response(
            client, "PATCH", HUB + "/" + ident, json={"properties": values}
        )
        if result.json()["id"] != ident:
            raise ValueError("Contact service returned a different record")
    else:
        await response(
            client, "PATCH", SF + "/sobjects/Contact/Id/" + ident, json=values
        )
