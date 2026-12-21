"""Compile the reviewed snapshot into offline helpers and project-scoped Nginx snippets."""
import argparse
import ast
import ipaddress
import json
import re

from update import CACHE, POLICY, ROOT, SNAP, network, require, save, validate_snapshot

TARGET = ROOT.parent / "src/tg2cloud/deployment/proxy/rendering.py"


def compile_rules():
    agents = POLICY["official"] + (POLICY["compatibility"] if POLICY["enableCompatibility"] else [])
    require(all(re.fullmatch("[A-Za-z0-9-]+", x) for x in agents))
    snapshot = json.loads(SNAP.read_bytes()) if SNAP.exists() else {}
    validate_snapshot(snapshot)
    ranges = {network(x) for item in snapshot.values() for x in item["deny"]}
    def collapse(version):
        return ipaddress.collapse_addresses(n for n in ranges if n.version == version)
    denies = [str(n) for v in (4, 6) for n in collapse(v)]
    return ("|".join(agents), " ".join(denies))


def emit(target, first, second, values, write):
    original = target.read_text(encoding="utf8")
    result, count = re.subn(rf'^{first} = .*\n{second} = .*$',
                            f'{first} = "{values[0]}"\n{second} = "{values[1]}"', original, flags=re.MULTILINE)
    require(count == 1, "unexpected template")
    ast.parse(result)
    if write:
        if original != result:
            tmp = target.with_suffix(".py.candidate")
            with tmp.open("x", encoding="utf8", newline="\n") as f:
                f.write(result)
            tmp.replace(target)
    elif original != result:
        raise SystemExit("Stale helper. Review policy and run python security/generate.py --write")

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--write", action="store_true")
    args = parser.parse_args()
    agents, ranges = compile_rules()
    require(set(POLICY["domains"]) == {"anthropic.com", "claude.ai", "claude.com"})
    snapshot = json.loads(SNAP.read_bytes()) if SNAP.exists() else {}
    destinations = [str(network(v)) for v in snapshot.get("addresses", {}).get("destinations", [])]
    emit(TARGET, "_AGENTS", "_NETWORKS", (agents, ranges), args.write)
    emit(TARGET.parents[2]/"__init__.py", "_PROVIDERS", "_DESTINATIONS",
         (" ".join(POLICY["domains"]), " ".join(destinations)), args.write)
    if args.write:
        CACHE.mkdir(parents=True, exist_ok=True)
        save(CACHE/"egress.json", {"deny_domains_and_subdomains": POLICY["domains"],
             "deny_destinations": destinations})
    print("Nginx rules:", len(agents.split("|")), "agents,", len(ranges.split()), "prefixes")


if __name__ == "__main__":
    main()
