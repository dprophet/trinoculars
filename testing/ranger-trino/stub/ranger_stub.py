#!/usr/bin/env python3
"""Throwaway contract stub for Workstream C: serve a saved Ranger export as Ranger Admin would.

It implements the endpoints a stock Ranger plugin polls (Path A) and the export document a policy
puller fetches (Path B), from a Ranger export JSON file on disk. Standard library only.

Path A, both plain and /secure/ variants:
    GET /service/plugins/[secure/]policies/download/{service}?lastKnownVersion=N
    GET /service/roles/[secure/]download/{service}?lastKnownRoleVersion=N
    GET /service/tags/[secure/]download/{service}?lastKnownVersion=N
Path B:
    GET /service/plugins/policies/exportJson[?serviceName=a,b]

Behaviour copied from Ranger Admin 2.9.0 (captured from the test rig):
    - a download answers 304 when lastKnownVersion equals the current version, else 200;
    - an unknown service is 404 on download, and exportJson for an unknown service is 204;
    - exportJson without serviceName returns every service in the file.

The policy file is re-read when its modification time changes, and each change bumps
policyVersion, so a plugin's polling picks up edits without a restart.

Configuration (environment):
    STUB_POLICIES      Ranger export JSON ({"policies": [...]}) to serve.            (required)
    STUB_SERVICE_DEF   Service definition JSON embedded in ServicePolicies.          (required)
    STUB_SERVICE       Serve every policy as this service name, rewriting each
                       policy's "service". Unset: serve services as found in the file.
    STUB_PORT          Listen port. Default 6081.

Authentication is not checked: any or no credentials are accepted. Test use only.
"""

import json
import os
import re
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

POLICIES_FILE = os.environ["STUB_POLICIES"]
SERVICE_DEF_FILE = os.environ["STUB_SERVICE_DEF"]
SERVICE_OVERRIDE = os.environ.get("STUB_SERVICE") or None
PORT = int(os.environ.get("STUB_PORT", "6081"))

ROLE_VERSION = 1
TAG_VERSION = 1

POLICY_DOWNLOAD = re.compile(r"^/service/plugins/(?:secure/)?policies/download/([^/]+)$")
ROLE_DOWNLOAD = re.compile(r"^/service/roles/(?:secure/)?download/([^/]+)$")
TAG_DOWNLOAD = re.compile(r"^/service/tags/(?:secure/)?download/([^/]+)$")
EXPORT = "/service/plugins/policies/exportJson"


def now_ms():
    return int(time.time() * 1000)


class PolicyStore:
    """The policy file, reloaded on change, with a version that increases on every reload."""

    def __init__(self):
        self._lock = threading.Lock()
        self._mtime = None
        self.version = 0
        self.update_time = 0
        self.by_service = {}
        with open(SERVICE_DEF_FILE) as f:
            self.service_def = json.load(f)
        self.refresh()

    def refresh(self):
        with self._lock:
            mtime = os.stat(POLICIES_FILE).st_mtime_ns
            if mtime == self._mtime:
                return
            with open(POLICIES_FILE) as f:
                document = json.load(f)
            by_service = {}
            for policy in document.get("policies", []):
                if SERVICE_OVERRIDE:
                    policy = dict(policy, service=SERVICE_OVERRIDE)
                by_service.setdefault(policy["service"], []).append(policy)
            self.by_service = by_service
            self._mtime = mtime
            self.version += 1
            self.update_time = now_ms()
            counts = ", ".join(f"{name}={len(p)}" for name, p in sorted(by_service.items()))
            log(f"loaded {POLICIES_FILE}: version {self.version}: {counts}")


def log(message):
    print(f"{time.strftime('%Y-%m-%dT%H:%M:%S')} {message}", file=sys.stderr, flush=True)


def int_param(query, name):
    try:
        return int(query.get(name, ["-1"])[0])
    except ValueError:
        return -1


class Handler(BaseHTTPRequestHandler):
    store = None

    def do_GET(self):
        url = urlsplit(self.path)
        query = parse_qs(url.query)
        self.store.refresh()

        if match := POLICY_DOWNLOAD.match(url.path):
            return self.policies(match.group(1), int_param(query, "lastKnownVersion"))
        if match := ROLE_DOWNLOAD.match(url.path):
            return self.roles(match.group(1), int_param(query, "lastKnownRoleVersion"))
        if match := TAG_DOWNLOAD.match(url.path):
            return self.tags(match.group(1), int_param(query, "lastKnownVersion"))
        if url.path == EXPORT:
            return self.export(query.get("serviceName", [None])[0])
        self.reply(404, {"msgDesc": f"stub does not implement {url.path}"})

    def policies(self, service, last_known):
        policies = self.store.by_service.get(service)
        if policies is None:
            return self.reply(404, {"msgDesc": f"unknown service {service}"})
        if last_known == self.store.version:
            return self.reply(304)
        self.reply(200, {
            "serviceName": service,
            "serviceId": 1,
            "policyVersion": self.store.version,
            "policyUpdateTime": self.store.update_time,
            "policies": policies,
            "serviceDef": self.store.service_def,
            "auditMode": "audit-default",
            "serviceConfig": {},
        })

    def roles(self, service, last_known):
        if service not in self.store.by_service:
            return self.reply(404, {"msgDesc": f"unknown service {service}"})
        if last_known == ROLE_VERSION:
            return self.reply(304)
        self.reply(200, {"serviceName": service, "roleVersion": ROLE_VERSION, "roleUpdateTime": self.store.update_time})

    def tags(self, service, last_known):
        if service not in self.store.by_service:
            return self.reply(404, {"msgDesc": f"unknown service {service}"})
        if last_known == TAG_VERSION:
            return self.reply(304)
        self.reply(200, {
            "op": "add_or_update",
            "serviceName": service,
            "tagVersion": TAG_VERSION,
            "isDelta": False,
            "tagsChangeExtent": "ALL",
            "isTagsDeduped": True,
        })

    def export(self, service_names):
        if service_names:
            wanted = [name.strip() for name in service_names.split(",")]
            policies = [p for name in wanted for p in self.store.by_service.get(name, [])]
            if not policies:
                return self.reply(204)
        else:
            policies = [p for name in sorted(self.store.by_service) for p in self.store.by_service[name]]
        self.reply(200, {
            "metaDataInfo": {"Host name": "ranger-stub", "Exported by": "ranger-stub", "Export time": time.strftime("%b %d, %Y %H:%M:%S")},
            "policies": policies,
        })

    def reply(self, status, body=None):
        payload = b"" if body is None else json.dumps(body).encode()
        self.send_response(status)
        if body is not None:
            self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def log_message(self, fmt, *args):
        log(f"{self.address_string()} {fmt % args}")


def main():
    Handler.store = PolicyStore()
    server = ThreadingHTTPServer(("0.0.0.0", PORT), Handler)
    log(f"listening on {PORT}")
    server.serve_forever()


if __name__ == "__main__":
    main()
