from datetime import UTC, datetime


def timestamp(value):
    if value is None:
        return None
    if isinstance(value, (int, float)):
        return value
    try:
        date = datetime.fromisoformat(value)
    except ValueError:
        date = datetime.strptime(value, "%m/%d/%Y %H:%M:%S %z")
    return (date if date.tzinfo else date.replace(tzinfo=UTC)).timestamp()
