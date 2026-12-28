"""Print the public workflow, business-hours and lead capture slice of app.openapi() as JSON.

Only these routes are part of the client contract (the omnichannel guide's
section 6c, the lead capture guide); the rest of the app's schema is not published. Run from service_backend/ so `app` imports.
"""
import json
import sys

from app.main import app

PREFIXES = (
    "/api/v1/omnichannel/workflows",
    "/api/v1/omnichannel/business-hours",
    "/api/v1/lead-capture",
)

spec = app.openapi()
spec["paths"] = {
    path: item for path, item in sorted(spec["paths"].items()) if path.startswith(PREFIXES)
}
if not spec["paths"]:
    sys.exit("no public routes found in app.openapi()")
# Unused component schemas would make the committed file churn on every
# unrelated backend change, so keep only what the kept routes reference.
text = json.dumps(spec["paths"])
schemas = spec.get("components", {}).get("schemas", {})
keep: set[str] = set()
todo = [n for n in schemas if f"/schemas/{n}\"" in text]
while todo:
    name = todo.pop()
    if name in keep:
        continue
    keep.add(name)
    body = json.dumps(schemas[name])
    todo.extend(n for n in schemas if n not in keep and f"/schemas/{n}\"" in body)
spec["components"] = {"schemas": {n: schemas[n] for n in sorted(keep)}}
spec["info"] = {"title": "Foundryx shared service public API (client slice)", "version": "1"}
json.dump(spec, sys.stdout, indent=2, sort_keys=True)
