"""Offline identity-management transport. Records invitations without issuing credentials."""
import json

import httpx


class Directory:
    def __init__(self):
        self.orgs = {}
        self.users = {}
        self.projects = {}
        self.roles = {}
        self.sent = []
        self.paths = []

    def __call__(self, request):
        path = request.url.path
        self.paths.append(str(request.url))
        data = json.loads(request.content) if request.content else {}
        org = request.headers.get("x-zitadel-orgid")
        if path.endswith("organizations/_search"):
            found = self.orgs.get(data["queries"][0]["idQuery"]["id"])
            result = {"result": [found] if found else []}
        elif path == "/v2/organizations":
            org = data["organizationId"]
            self.orgs[org] = {"id": org, "name": data["name"]}
            result = {"organizationId": org}
        elif path == "/v2/users/human":
            user = data["userId"]
            assert data["organization"]["orgId"] == org and data["username"] == user
            self.users[user] = {"userId": user, "details": {"resourceOwner": org}}
            result = {"userId": user}
        elif request.method == "GET" and path.startswith("/v2/users/"):
            user = self.users.get(path.rsplit("/", 1)[-1])
            if not user:
                return httpx.Response(404)
            result = {"user": user}
        elif path.endswith("/projectgrants/_search"):
            found = self.projects.get(data["queries"][1]["grantedOrgIdQuery"]["grantedOrgId"])
            result = {"result": [found] if found else []}
        elif "/projects/" in path and path.endswith("/grants"):
            org = data["grantedOrgId"]
            grant = str(len(self.projects) + 1)
            self.projects[org] = {"grantId": grant, "grantedOrgId": org, "projectId": path.split("/")[-2],
                                  "grantedRoleKeys": data["roleKeys"], "state": "PROJECT_GRANT_STATE_ACTIVE"}
            result = {"grantId": grant}
        elif path.endswith("/users/grants/_search"):
            user = data["queries"][1]["userIdQuery"]["userId"]
            found = self.roles.get((org, user))
            result = {"result": [found] if found else []}
        elif path.endswith("/grants") and "/users/" in path:
            user = path.split("/")[-2]
            self.roles[org, user] = {"userId": user, "roleKeys": data["roleKeys"], "details": {"resourceOwner": org}}
            result = {}
        elif path.endswith("/invite_code"):
            user = path.split("/")[-2]
            assert (org, user) in self.roles
            self.sent.append((org, user))
            result = {}
        else:
            raise AssertionError((request.method, path))
        return httpx.Response(200, json=result)
