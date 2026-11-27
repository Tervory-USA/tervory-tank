"""Generate, then read, a million-row CSV using the same reader as import preview."""

import csv
import json
import resource
import sys
from pathlib import Path
from tempfile import TemporaryFile
from time import perf_counter

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tank"))
from exchange_formats import read_rows


def main():
    with TemporaryFile(mode="w+", encoding="utf-8", newline="") as data:
        writer = csv.writer(data)
        writer.writerow(["id", "name"])
        for i in range(1_000_000):
            writer.writerow([i, f"Record {i}"])
        data.flush()
        size = data.buffer.tell()
        start = perf_counter()
        with read_rows(data.buffer, "csv") as (metadata, rows):
            for index, (record, error) in enumerate(rows, 1):
                assert error is None and record["id"] == str(index - 1)
        seconds = perf_counter() - start
        assert index == 1_000_000
        print(
            json.dumps(
                {
                    **metadata,
                    "rows": index,
                    "bytes": size,
                    "seconds": seconds,
                    "rows_per_second": round(index / seconds),
                    "peak_rss_mib": resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
                    / 1024,
                }
            )
        )


if __name__ == "__main__":
    main()
