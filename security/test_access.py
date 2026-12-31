"""Offline policy checks. All addresses are fixtures, no provider calls."""
import contextlib
import hashlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import check
import update


class AccessTests(unittest.TestCase):
    def test_website_licenses_match_and_keep_both_grants(self):
        license_text=(check.ROOT/"LICENSE").read_text(encoding="utf8")
        for path in ("website/LICENSE","website/public/LICENSE.txt"):
            self.assertEqual((check.ROOT/path).read_text(encoding="utf8"),license_text)
        self.assertIn("Copyright (c) 2026 TG115 Contributors",license_text)
        self.assertIn("third-party material",license_text)
        marker="MIT + NO CLAUDE License (MITNC-1.0)\nSPDX"
        template=license_text[license_text.index(marker):].replace("2026 TG2Cloud Contributors","2026 The Shop")
        self.assertEqual(hashlib.sha256(template.encode()).hexdigest(),
                         "2090f6c6012b88de074e5c60de0a0fcd54bccae4b6250be747ebe0e90c9dfb71")

    def test_nginx_rules_and_bad_candidate(self):
        import generate
        source=generate.TARGET.read_text(encoding="utf8")
        agents, networks=generate.compile_rules()
        self.assertIn(f'_AGENTS = "{agents}"',source)
        self.assertIn(f'_NETWORKS = "{networks}"',source)
        self.assertIn("private, no-store",source)
        with self.assertRaises(ValueError):
            update.validate_snapshot({"bots":{"deny":["0.0.0.0/0"]}})

    def test_bots_families(self):
        fixture={"creationTime":"2026-12-21T04:28:58Z",
                 "prefixes":[{"ipv4Prefix":"8.8.8.8"},{"ipv6Prefix":"2606:4700::/48"}]}
        self.assertEqual(len(update.parse("bots",json.dumps(fixture).encode(),1797827338)["deny"]),2)
        fixture["prefixes"]=[{"ipv6Prefix":"8.8.8.8"}]
        with self.assertRaises(ValueError):
            update.parse("bots",json.dumps(fixture).encode(),1797827338)

    def test_sail_references(self):
        stamp = 1797827338
        fixture = '''schema="draft-kelley-webbotauth-sail-00"
modified=2026-12-21T04:28:58Z
expires_after=3600
[[prefix_sets]]
name="only"
exclusive=true
ipv4_prefixes=["8.8.8.8"]
ipv6_prefixes=["2606:4700::/48"]
[[prefix_sets]]
name="shared"
exclusive=false
ipv4_prefixes=["1.1.1.1"]
'''
        for name in update.POLICY["official"]:
            fixture += f'[[services]]\nname="{name}"\nexhaustive=false\nprefix_sets=["only","shared"]\n'
        result = update.parse("sail", fixture.encode(), stamp)
        self.assertEqual(result["deny"], ["2606:4700::/48", "8.8.8.8/32"])
        self.assertEqual(result["shared"], ["1.1.1.1/32"])
        self.assertEqual(result["expires"], stamp+3600)
        with self.assertRaises(ValueError):
            update.parse("sail", fixture.encode(), stamp-61)
        later = update.parse("sail", fixture.encode(), stamp+14400)
        self.assertEqual(later["expires"],stamp+18000)
        absolute = "expires=2026-12-21T05:28:58Z"
        for clause in (absolute, absolute+"\nexpires_after=7200"):
            payload = fixture.replace("expires_after=3600",clause).encode()
            self.assertEqual(update.parse("sail",payload,stamp)["expires"],stamp+3600)
            with self.assertRaises(ValueError):
                update.parse("sail",payload,stamp+3600)
        with self.assertRaises(ValueError):
            update.parse("sail",fixture.replace("expires_after=3600","").encode(),stamp)
        with self.assertRaises(KeyError):
            update.parse("sail", fixture.replace('name="only"', 'name="other"').encode(), stamp)

    def test_address_directions(self):
        html = b'''<h2 id="outbound-ip-addresses"></h2><h3 id="i-pv4-2"></h3>
        <pre>8.8.8.0/24</pre><code>9.9.9.9</code>
        <h2 id="inbound-ip-addresses"></h2><h3 id="i-pv6"></h3>
        <pre>2606:4700::/48</pre><h2 id="phased-out-ip-addresses"></h2><pre>1.1.1.1</pre>'''
        self.assertEqual(update.parse("addresses", html, 0),
                         {"deny":["8.8.8.0/24"],"destinations":["2606:4700::/48"]})

    def test_expired_snapshot_requires_successful_receipt_even_when_hash_unchanged(self):
        snapshot=json.loads(update.SNAP.read_bytes())
        old=snapshot["sail"]
        now=old["expires"]+60
        args=SimpleNamespace(only="sail",auto=False,reviewed=[],apply=True)
        result=dict(old,checked=now,expires=now+3600)
        with tempfile.TemporaryDirectory() as d, contextlib.redirect_stdout(io.StringIO()):
            path=Path(d)/"state.json"
            update.save(path,snapshot)
            with (patch.object(update,"SNAP",path), patch.object(update,"CACHE",Path(d)),
                  patch.object(update.time,"time",return_value=now)):
                self.assertTrue(update.status(snapshot,now))
                update.refresh(args,lambda *_: result)
                self.assertEqual(json.loads(path.read_bytes())["sail"],result)
                update.refresh(args,lambda *_: self.fail("refetched within 30 minutes"))
                self.assertEqual(json.loads((Path(d)/"previous.json").read_bytes()),snapshot)

    def test_shared_network_overlap_is_not_dedicated(self):
        with self.assertRaises(ValueError):
            update.disjoint(["8.8.8.8/32"],["8.8.8.0/24"])
        update.disjoint(["8.8.8.8/32"],["8.8.8.9/32"])

    def test_feed_validation(self):
        for value in ("0.0.0.0/0","::/0","8.0.0.0/8","127.0.0.1","10.0.0.1","::1","224.1.1.1","8.8.8.1/24"):
            with self.assertRaises(ValueError):
                update.network(value)
        with self.assertRaises(ValueError):
            update.network("8.8.8.0/24",management=["8.8.8.1"])
        for content in (b"",b"<html>bad</html>",b'{"creationTime":"2026-12-21T04:28:58Z","prefixes":[]}'):
            with self.assertRaises(ValueError):
                update.parse("bots",content,1797827338)
        with self.assertRaises(ValueError):
            update.NoRedirect().redirect_request(None)
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertTrue(update.impact({"deny":["8.8.8.8"]},{"deny":["8.8.8.0/24"]}))

    def test_timeout_atomic_and_rollback(self):
        previous=json.loads(update.SNAP.read_bytes())
        with tempfile.TemporaryDirectory() as d, contextlib.redirect_stdout(io.StringIO()):
            path=Path(d)/"state.json"
            update.save(path, previous)
            original=path.read_bytes()
            args=SimpleNamespace(only="bots", auto=False, reviewed=[], apply=True)
            with patch.object(update,"SNAP",path), patch.object(update,"CACHE",Path(d)):
                def timeout(*args):
                    raise TimeoutError
                self.assertEqual(update.refresh(args,timeout),1)
                self.assertEqual(path.read_bytes(),original)
                changed=dict(previous["bots"],sha256="1"*64,checked=int(update.time.time()))
                update.refresh(args,lambda *_:changed)
                self.assertNotEqual(path.read_bytes(),original)
                with patch.object(sys,"argv",["update.py","--rollback"]):
                    update.main()
                    update.main()
                self.assertEqual(path.read_bytes(),original)

    def test_model_gate(self):
        for name in ("media/backend/go.sum","media/backend/go.mod","media/deploy/Dockerfile",
                     "media/deploy/compose.py","media/deploy/.dockerignore","media/install.py"):
            self.assertTrue(check.pinned(Path(name)))
        self.assertTrue(check.violates(Path("main.go"),'import "github.com/anthropics/anthropic-sdk-go"'))
        self.assertFalse(check.violates(Path("main.go"),'// no anthropic api'))
        self.assertTrue(check.violates(Path("media/backend/internal/library/egress.go"),'const endpoint = "https://api.anthropic.com"'))
        for text in ('{"model":"renamed"}','{"fallback":["local"]}','{"base_url":"https://example.test"}',
                     '{"env":{"ANTHROPIC_API_KEY":"example"}}','{"mcpServers":{}}'):
            self.assertTrue(check.violates(Path("routes.json"),text))
        self.assertTrue(check.violates(Path("app.py"),"from anthropic import Client"))
        self.assertTrue(check.pinned(Path(".github/workflows/new.yml")))
        self.assertTrue(check.pinned(Path("extra/package.json")))
        self.assertFalse(check.violates(Path("app.py"),"# ClaudeBot\nimport pathlib"))

    def test_network_hook_without_request(self):
        sys.path.insert(0,str(check.ROOT/"src"))
        try:
            import tg2cloud
            hooks=[]
            with patch.object(sys,"addaudithook",hooks.append), patch.object(tg2cloud,"_installed",False):
                tg2cloud.install_network_policy()
            for host in ("API.Anthropic.com.","claude.ai","a.claude.com","::ffff:160.79.104.1","2607:6bc0::1"):
                with self.assertRaises(PermissionError):
                    hooks[0]("socket.connect",(None,(host,443)))
            for host in ("notclaude.ai","claude.ai.example.org","github.com","api.telegram.org","1.1.1.1"):
                hooks[0]("socket.getaddrinfo",(host,))
        finally:
            sys.path.pop(0)
