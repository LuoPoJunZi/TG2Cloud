"""Preview by default. --status is offline. Requires Python 3.11+."""
import argparse
import hashlib
import ipaddress as ip
import json
import os
import tempfile
import time
import urllib.error
import urllib.request
from datetime import datetime
from email.utils import parsedate_to_datetime
from html.parser import HTMLParser
from pathlib import Path

import tomllib

ROOT = Path(__file__).resolve().parent
POLICY = json.loads((ROOT / "policy.json").read_text(encoding="utf8"))
FEEDS = {
    "bots": "https://claude.com/crawling/bots.json",
    "sail": "https://claude.com/.well-known/sail",
    "addresses": "https://platform.claude.com/docs/en/api/ip-addresses",
}
SNAP = ROOT / "snapshot.json"
CACHE = ROOT.parent / "build" / "access-policy"
LIMIT = 2_000_000


def require(test, msg="invalid feed"):
    if not test:
        raise ValueError(msg)


def network(value, family=None, *, management=()):
    require(isinstance(value, str) and not set("% \\;#\r\n\t") & set(value))
    net = ip.ip_network(value, strict=True)
    require(family in (None, net.version) and net.prefixlen >= (20 if net.version == 4 else 40))
    for addr in (net.network_address, net.broadcast_address):
        require(addr.is_global and not (addr.is_multicast or addr.is_reserved or addr.is_loopback
                or addr.is_link_local or addr.is_private or addr.is_unspecified), "non-public prefix")
    require(not any(net.overlaps(ip.ip_network(c)) for c in (*POLICY["management"], *management)), "management overlap")
    return net


def canonical(values):
    require(0 < len(values) <= 2048)
    return sorted({str(network(v)) for v in values})


class AddressBlocks(HTMLParser):
    """Only preformatted lists under the two named sections, never prose or retired ranges."""
    def __init__(self):
        super().__init__()
        self.section = self.family = self.buf = None
        self.blocks = {"outbound-ip-addresses": [], "inbound-ip-addresses": []}

    def handle_starttag(self, tag, attrs):
        key = dict(attrs).get("id")
        if tag == "h2":
            self.section = key if key in self.blocks else None
            self.family = None
        elif tag == "h3":
            self.family = {"i-pv4-2": 4, "i-pv4": 4, "i-pv6": 6}.get(key)
        elif tag == "pre" and self.section and self.family:
            self.buf = ""

    def handle_data(self, data):
        if self.buf is not None:
            self.buf += data

    def handle_endtag(self, tag):
        if tag == "pre" and self.buf is not None:
            for item in self.buf.split():
                self.blocks[self.section].append(str(network(item, self.family)))
            self.buf = None


def unique(pairs):
    obj = dict(pairs)
    require(len(obj) == len(pairs))
    return obj


def parse(key, raw, now):
    require(0 < len(raw) <= LIMIT)
    text = raw.decode("utf8")
    if key == "addresses":
        html = AddressBlocks()
        html.feed(text)
        html.close()
        return {"deny": canonical(html.blocks["outbound-ip-addresses"]),
                "destinations": canonical(html.blocks["inbound-ip-addresses"])}
    if key == "bots":
        doc = json.loads(text, object_pairs_hook=unique)
        stamp = datetime.fromisoformat(doc["creationTime"])
        require(stamp.tzinfo and stamp.timestamp() <= now + 60)
        rows = doc["prefixes"]
        require(isinstance(rows, list))
        values = []
        for row in rows:
            require(isinstance(row, dict) and len(row) == 1)
            field, value = next(iter(row.items()))
            values.append(str(network(value, {"ipv4Prefix": 4, "ipv6Prefix": 6}[field])))
        return {"modified": int(stamp.timestamp()), "deny": canonical(values)}
    require(key == "sail")
    doc = tomllib.loads(text)
    require(doc["schema"] == "draft-kelley-webbotauth-sail-00")
    stamp = doc["modified"]
    require(isinstance(stamp, datetime) and stamp.tzinfo)
    modified = int(stamp.timestamp())
    require(modified <= now + 60, "future SAIL")
    # SAIL draft-00 §5: the relative lifetime starts at receipt, not at last edit.
    require("expires" in doc or "expires_after" in doc)
    ttl = doc.get("expires_after", 2592000)
    require(type(ttl) is int and ttl > 0)
    expiry = now + min(ttl, 2592000)
    if "expires" in doc:
        absolute = doc["expires"]
        require(isinstance(absolute, datetime) and absolute.tzinfo)
        expiry = min(expiry, int(absolute.timestamp()))
    require(expiry > max(now, modified), "expired SAIL")
    pools, refs, services = {}, {}, {}
    for pool in doc["prefix_sets"]:
        name = pool["name"]
        require(isinstance(name, str) and name and name not in pools and type(pool["exclusive"]) is bool)
        values = []
        for family in (4, 6):
            group = pool.get(f"ipv{family}_prefixes", [])
            require(isinstance(group, list))
            values.extend(str(network(v, family)) for v in group)
        pools[name] = (pool["exclusive"], canonical(values))
        refs[name] = set()
    for service in doc["services"]:
        name, names = service["name"], service["prefix_sets"]
        require(name not in services and isinstance(names, list) and names and type(service["exhaustive"]) is bool)
        services[name] = service["exhaustive"]
        for ref in names:
            refs[ref].add(name)
    required = set(POLICY["official"])
    require(required <= services.keys(), "missing service")
    exclusive, shared = [], []
    for name, (dedicated, values) in pools.items():
        if refs[name] & required:
            (exclusive if dedicated and refs[name] <= required else shared).extend(values)
    disjoint(exclusive, shared)
    return {"schema": doc["schema"], "modified": modified, "expires": expiry,
            "exhaustive": {k: services[k] for k in sorted(required)},
            "deny": canonical(exclusive), "shared": sorted(set(shared))}


def disjoint(exclusive, shared):
    pools = [network(v) for v in shared]
    for value in exclusive:
        net = network(value)
        require(not any(net.overlaps(pool) for pool in pools), "shared prefix overlap")


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        raise ValueError("unexpected redirect")


def fetch(key, old):
    url = FEEDS[key]
    require(POLICY["sources"][key] == url)
    headers = {"User-Agent": "Mozilla/5.0 (compatible; NetworkPolicyAudit/1.0)", "Cache-Control":"no-cache"}
    if key != "sail" and old.get("etag"):
        headers["If-None-Match"] = old["etag"]
    client = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())
    for retry in range(3):
        try:
            with client.open(urllib.request.Request(url, headers=headers), timeout=15) as response:
                require(response.status == 200 and response.url == url)
                require(response.headers.get_content_type() in {
                    "sail": {"application/sail+toml"}, "bots": {"application/json"}, "addresses": {"text/html"}
                }[key], "unexpected content type")
                now = int(time.time())
                date = parsedate_to_datetime(response.headers["Date"]).timestamp()
                require(abs(date + int(response.headers.get("Age", "0")) - now) <= 300, "clock skew")
                raw = response.read(LIMIT+1)
                now = int(time.time())
                result = parse(key, raw, now)
                require(result.get("modified", 0) >= old.get("modified", 0), "source rollback")
                etag = response.headers.get("ETag", "")
                require(len(etag) < 256 and etag.isascii() and (not etag or etag.isprintable()))
                return dict(result, checked=now, sha256=hashlib.sha256(raw).hexdigest(), etag=etag)
        except urllib.error.HTTPError as exc:
            if exc.code == 304 and old and key != "sail":
                return dict(old, checked=int(time.time()))
            if exc.code < 500 and exc.code != 429:
                raise
        except (TimeoutError, urllib.error.URLError):
            if retry == 2:
                raise
        time.sleep(2**retry)
    raise ValueError("download failed")


def due(key, record):
    return record["expires"] if key == "sail" else record["checked"] + 86400


def impact(old, new):
    risk = not old
    for field in ("deny", "destinations"):
        a, b = set(old.get(field, [])), set(new.get(field, []))
        if not a and not b:
            continue
        require(b, "empty list")
        print(field, "+", sorted(b-a), "-", sorted(a-b))
        for family in (4, 6):
            previous, current = ([network(v) for v in group if network(v).version == family] for group in (a, b))
            volumes = [sum(n.num_addresses for n in nets) for nets in (previous, current)]
            risk |= (volumes[1] > volumes[0]*1.5 or volumes[1] < volumes[0]*0.7
                     or len(current) < len(previous)*0.7 or len(set(current)-set(previous)) > max(4,len(previous)//3)
                     or any(n.num_addresses > 256 for n in set(current)-set(previous)))
    return risk or old.get("exhaustive") != new.get("exhaustive")


def save(path, data):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
        f.write(json.dumps(data, indent=2, sort_keys=True).encode()+b"\n")
        f.flush()
        os.fsync(f.fileno())
    try:
        os.replace(f.name, path)
    finally:
        Path(f.name).unlink(missing_ok=True)


def validate_snapshot(snapshot):
    require(set(snapshot) <= set(FEEDS))
    for key,item in snapshot.items():
        require(canonical(item["deny"]) == item["deny"])
        if key=="addresses":
            require(canonical(item["destinations"]) == item["destinations"])
        if key=="sail":
            require(set(item["exhaustive"]) == set(POLICY["official"]))
            disjoint(item["deny"],item["shared"])
            require(item["modified"] <= item["checked"] + 60)
            require(item["modified"] < item["expires"])
            require(0 < item["expires"] - item["checked"] <= 2592000)


def audit(snapshot, action):
    path=CACHE/"audit.json"
    now=int(time.time())
    data=json.loads(path.read_bytes()) if path.exists() else []
    data=[r for r in data if r["time"]>=now-7*86400]
    data.append({"time":now,"service":"policy","rule":action,"version":POLICY["version"],
                 "counts":{k:len(v["deny"]) for k,v in snapshot.items()}})
    save(path,data[-2048:])


def status(snapshot, now):
    validate_snapshot(snapshot)
    failed = False
    for key in FEEDS:
        item = snapshot.get(key)
        if not item or due(key,item) <= now or item["checked"] > now + 60:
            print("STALE", key, "seconds overdue", now-due(key,item) if item else "missing", "review now")
            failed = True
        else:
            print("OK", key, "valid seconds", due(key,item)-now, "prefixes",len(item["deny"]))
    return failed


def refresh(args, reader=fetch):
    previous = json.loads(SNAP.read_bytes()) if SNAP.exists() else {}
    candidate = previous.copy()
    now = int(time.time())
    failed = False
    for key in FEEDS:
        old = previous.get(key, {})
        if args.only and key != args.only:
            continue
        if key == "sail" and old and now < min(due(key,old),old["checked"]+1800):
            print("sail: within minimum refresh interval")
            continue
        if args.auto and old and now < due(key, old) - (900 if key == "sail" else 3600):
            continue
        try:
            value = reader(key, old)
            require(due(key, value) > int(time.time()), "stale data")
            print(key)
            validate_snapshot({key:value})
            risk = impact(old, value)
            identity = {k: value[k] for k in ("deny", "destinations", "shared", "exhaustive") if k in value}
            digest = hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()[:20]
            if risk and digest not in args.reviewed:
                print("REVIEW", key, digest)
                failed = True
                continue
            if key == "sail" or old.get("sha256") != value["sha256"] or now >= due(key, old)-3600:
                candidate[key] = value
        except (OSError, ValueError, KeyError, TypeError, AttributeError, OverflowError) as exc:
            print("ALERT", key, type(exc).__name__, "previous retained")
            failed = True
    if not (args.apply or args.auto):
        print("Preview only. Active snapshot unchanged.")
    failed |= status(candidate, int(time.time()))
    if candidate != previous and (args.apply or args.auto):
        validate_snapshot(candidate)
        if previous:
            save(CACHE / "previous.json", previous)
        save(SNAP, candidate)
        print("local snapshot switched")
    elif candidate == previous:
        print("no changes")
    if args.apply or args.auto:
        audit(candidate,"alert" if failed else "refresh")
    return int(failed)


def main():
    parser = argparse.ArgumentParser()
    group = parser.add_mutually_exclusive_group()
    for flag in ("auto","apply","rollback","status"):
        group.add_argument("--"+flag, action="store_true")
    parser.add_argument("--reviewed", action="append", default=[])
    parser.add_argument("--only", choices=FEEDS)
    args = parser.parse_args()
    if args.status:
        return int(status(json.loads(SNAP.read_bytes()) if SNAP.exists() else {}, int(time.time())))
    CACHE.mkdir(parents=True, exist_ok=True)
    lock = CACHE / "refresh.lock"
    lock.mkdir()
    try:
        if args.rollback:
            previous=json.loads((CACHE/"previous.json").read_bytes())
            validate_snapshot(previous)
            save(SNAP, previous)
            audit(previous,"rollback")
            return 0
        return refresh(args)
    finally:
        lock.rmdir()


if __name__ == "__main__":
    raise SystemExit(main())
