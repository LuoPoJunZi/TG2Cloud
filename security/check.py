"""Read only tracked project inputs, never local credentials or environment values."""
import argparse
import ast
import hashlib
import json
import re
import subprocess
from pathlib import Path

import tomllib

ROOT = Path(__file__).resolve().parent.parent
BASELINE = ROOT/"security/reviewed.json"
BANNED = re.compile(r"(?i)anthropic|claude(?:[._/-]?(?:code|api|ai|opus|sonnet|haiku|agent|cli|mcp|bot)|\b)|"
                    r"\b(?:bedrockruntime|bedrock-runtime|litellm|openrouter|vertexai|azure\.ai\.inference|"
                    r"openai|langchain|boto3|google\.genai|modelcontextprotocol|fastmcp|mcp)\b|"
                    r"(?:model|llm)[_-]?(?:alias|fallback|provider|name|id|route|endpoint|group)|"
                    r"\b(?:model|models|fallbacks?|api_key|base_url|mcpservers|llm)\b\s*[:=]")
ROUTES = {"model","models","modelid","modelname","modelgroup","fallback","fallbacks","modelalias",
          "modelrouter","llm","llmprovider","baseurl","apikey","mcpservers","defaultmodel","routesgroup"}
MANIFESTS = {"pyproject.toml","package.json","package-lock.json","pipfile","pipfile.lock","dockerfile",
             "gemfile","cargo.toml","go.mod","uv.lock","poetry.lock","yarn.lock","pnpm-lock.yaml"}


def inventory():
    data = subprocess.check_output(["git","ls-files","--cached","--others","--exclude-standard","-z"], cwd=ROOT)
    paths = []
    for n in data.decode().split("\0"):
        if not n:
            continue
        path = ROOT/n
        if path.is_symlink() or not path.resolve().is_relative_to(ROOT):
            raise ValueError("unreviewed linked input")
        if path.is_file():
            paths.append(Path(n))
    return paths


def pinned(p):
    path = p.as_posix().lower()
    if path in ("media/compose_setup.py", ".github/scripts/media_release.py"):
        return True
    if path in ("media/backend/go.sum", "media/deploy/.dockerignore", "media/deploy/compose.py",
                "media/deploy/lifecycle.py", "media/install.py", "media/deploy/console.py", "media/deploy/https.py",
                "media/deploy/prepare.py", "media/deploy/runtime.py", "media/deploy/health.py"):
        return True
    return (path.startswith(("requirements/",".github/workflows/",".github/actions/","packaging/compose/"))
            or p.name.lower() in MANIFESTS or p.name.lower().startswith(("requirements","dockerfile"))
            or p.suffix in (".lock",".yaml",".yml") or path in ("website/scripts/build.mjs","website/src/access.mjs",
                                                               "website/scripts/access.mjs"))


def digest(p, text):
    if p.name in ("package.json","package-lock.json"):
        doc = json.loads(text)
        doc.pop("version", None)
        doc.get("packages",{}).get("",{}).pop("version",None)
        text = json.dumps(doc, sort_keys=True)
    return hashlib.sha256(text.encode()).hexdigest()


def key_denied(key):
    return re.sub("[^a-z0-9]", "", str(key).lower()) in ROUTES or BANNED.search(str(key))


def active(value):
    if isinstance(value,dict):
        return any(key_denied(k) or active(v) for k,v in value.items())
    if isinstance(value,list):
        return any(map(active,value))
    return isinstance(value,str) and BANNED.search(value) is not None


def violates(p, text, *, yaml=False):
    name = p.name.lower()
    if name in {"mcp.json",".mcp.json","claude.json"} or ".claude" in p.parts:
        return True
    if p.suffix == ".go":
        # Exempt only exact declarations derived from the defensive policy.
        policy = json.loads((ROOT/"security/policy.json").read_bytes())
        agents = policy["official"] + (policy["compatibility"] if policy["enableCompatibility"] else [])
        expected = {
            "media/backend/internal/library/egress.go": 'var deniedDomains = []string{' +
                ', '.join(map(json.dumps, policy["domains"])) + '}',
            "media/backend/internal/library/http.go": 'var blocked = regexp.MustCompile("(?i)(^|[^a-z0-9_-])(' +
                '|'.join(agents) + ')([^a-z0-9_-]|$)")',
        }.get(p.as_posix())
        return any(active(line) for line in text.splitlines()
                   if line != expected and not line.lstrip().startswith("//"))
    if p.suffix == ".py":
        tree = ast.parse(text)
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and active(node.module):
                return True
            if isinstance(node, ast.alias) and active(node.name):
                return True
            if isinstance(node, ast.keyword) and node.arg and key_denied(node.arg):
                return True
            if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store) and node.id != "fallback" and key_denied(node.id):
                return True
            if isinstance(node, ast.Dict) and any(isinstance(k,ast.Constant) and key_denied(k.value)
                                                 and not (k.value == "fallback" and p.name == "naming.py") for k in node.keys):
                return True
            if isinstance(node, ast.Constant) and isinstance(node.value,str):
                if p.as_posix()=="src/tg2cloud/__init__.py" and node.value=="anthropic.com claude.ai claude.com":
                    continue
                if p.as_posix()=="src/tg2cloud/deployment/proxy/rendering.py" and node.value.startswith("ClaudeBot|"):
                    continue
                if active(node.value):
                    return True
        return False
    if p.suffix==".toml":
        return active(tomllib.loads(text))
    if p.suffix==".json":
        return active(json.loads(text))
    if p.suffix in (".yml",".yaml") and yaml:
        import yaml as parser
        return active(parser.safe_load(text))
    return active("\n".join(l for l in text.splitlines() if not l.lstrip().startswith(("#","//"))))


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("--yaml",action="store_true")
    args=parser.parse_args()
    for copy in ("website/LICENSE", "website/public/LICENSE.txt"):
        if (ROOT/copy).read_text(encoding="utf8") != (ROOT/"LICENSE").read_text(encoding="utf8"):
            raise SystemExit("Public license out of sync")
    baseline=json.loads(BASELINE.read_bytes())
    found={}
    failed=False
    for p in inventory():
        path=p.as_posix()
        if path.startswith(("tests/","website/tests/")) or p.suffix==".md" or path in {
            "security/check.py","security/generate.py","security/update.py","security/policy.json",
            "security/reviewed.json","security/snapshot.json","security/test_access.py"}:
            continue
        if p.name == ".env" or p.name.startswith(".env.") and not p.name.endswith(".example"):
            print("DENY: private environment file",path)
            failed=True
            continue
        if p.name.endswith("_test.go"):
            continue
        if not pinned(p) and p.suffix.lower() not in {".go",".py",".sh",".ps1",".js",".ts",".mjs",".cjs",".json",".toml",".yaml",".yml",".env",".example",".ini",".cfg",".conf"} and not path.startswith((".claude/",".vscode/",".cursor/")):
            continue
        text=(ROOT/p).read_text(encoding="utf-8-sig")
        if pinned(p):
            found[path]=digest(p,text)
        if path in {"website/src/access.mjs","website/scripts/access.mjs"}:
            continue  # Exact reviewed digest enforced below.
        if violates(p,text,yaml=args.yaml):
            print("DENY: unapproved provider, route, client or credential reference",path)
            failed=True
    for name in sorted(set(baseline)|set(found)):
        if baseline.get(name)!=found.get(name):
            print("REVIEW required: dependency, workflow, deployment or edge input",name)
            failed=True
    if json.loads((ROOT/"security/policy.json").read_bytes())["approvedModelRoutes"] != []:
        raise SystemExit("Model routes require provider verification and separate approval")
    if failed:
        raise SystemExit(1)
    print("Reviewed inputs:",len(found),"No model routes approved.")


if __name__=="__main__":
    main()
