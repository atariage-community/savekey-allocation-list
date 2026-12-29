import json
import re
import subprocess
import sys
from datetime import datetime, timezone
from functools import cache
from pathlib import Path

import yaml


def command(*args):
    return subprocess.check_output(args, encoding="utf-8", timeout=60)


def allocation_ranges(source, total_pages):
    data = yaml.safe_load(source)
    if not isinstance(data, dict) or not isinstance(data.get("allocations"), list):
        raise ValueError("missing allocations list")

    for allocation in data["allocations"]:
        if allocation.get("status") == "abandoned":
            continue
        try:
            start = allocation["pages"]["start"]
            end = allocation["pages"]["end"]
        except (KeyError, TypeError) as error:
            raise ValueError("missing page range") from error
        if type(start) is not int or type(end) is not int or not 0 <= start <= end < total_pages:
            raise ValueError("invalid page range")
        yield allocation, range(start, end + 1)


def occupied_pages(source, total_pages):
    return {page for _, pages in allocation_ranges(source, total_pages) for page in pages}


def page_ranges(pages):
    ranges = []
    for page in sorted(pages):
        if ranges and ranges[-1]["end"] == page - 1:
            ranges[-1]["end"] = page
        else:
            ranges.append({"start": page, "end": page})
    return ranges


def collect_claims(total_pages, confirmed):
    batches = json.loads(command(
        "gh", "api", "repos/{owner}/{repo}/pulls?state=open&base=main&per_page=100",
        "--paginate", "--slurp",
    ))
    pulls = sorted((pull for batch in batches for pull in batch), key=lambda pull: pull["number"])
    heads = sorted({pull["head"]["sha"] for pull in pulls})
    if any(not re.fullmatch(r"[0-9a-f]{40}", sha) for sha in heads):
        raise ValueError("invalid PR commit SHA")
    if heads:
        command("git", "fetch", "--no-tags", "--no-write-fetch-head", "origin", *heads)

    @cache
    def allocations_at(ref):
        if not command("git", "ls-tree", ref, "--", "allocations.yaml"):
            return ()
        return tuple(allocation_ranges(command("git", "show", f"{ref}:allocations.yaml"), total_pages))

    claims = []
    for pull in pulls:
        number = pull["number"]
        head = pull["head"]["sha"]
        base = command("git", "merge-base", "HEAD", head).strip()
        unavailable = confirmed | {page for _, pages in allocations_at(base) for page in pages}
        try:
            proposed = allocations_at(head)
        except (ValueError, yaml.YAMLError):
            print(f"Skipping PR #{number}: invalid allocations.yaml", file=sys.stderr)
            continue
        for allocation, requested in proposed:
            for pages in page_ranges(set(requested) - unavailable):
                metadata = {
                    key: value.strip()
                    for key, value in allocation.items()
                    if key in ("title", "developer", "platform") and isinstance(value, str) and value.strip()
                }
                claims.append({"pullNumber": number, "pages": pages, **metadata})
    return claims


def main():
    output = Path(sys.argv[1])
    source = Path("allocations.yaml").read_text(encoding="utf-8")
    total_pages = yaml.safe_load(source)["total_pages"]
    claims = collect_claims(total_pages, occupied_pages(source, total_pages))
    snapshot = {"generatedAt": datetime.now(timezone.utc).isoformat(), "claims": claims}
    output.write_text(json.dumps(snapshot, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()