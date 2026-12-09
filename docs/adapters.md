# Writing an adapter

The server is framework-free except for a few jobs that need to know the framework: listing routes with the dependencies that gate them, exporting the OpenAPI document, and listing the pages a person can open. An adapter does those jobs for one framework. Everything about a particular workspace (which dependency names mean "paid plan", who the test users are) stays in the workspace config.

## What ships

| Adapter | Capabilities | How it reads the app | `entry` in config |
|---|---|---|---|
| `fastapi` | `routes`, `openapi` | Imports the app in its own Python and walks the routers | Import string, default `main:app` |
| `django_drf` | `routes` | Walks the URL resolver and each view's permission and authentication classes, in the app's own Python | Settings module |
| `openapi_only` | `routes`, `openapi` | Reads a committed OpenAPI or Swagger file; a route's deps are its security schemes and scopes | The file, inside the app dir |
| `nextjs` | `routes`, `ux_routes` | App router folders: `page.*` files are pages, and `route.*` handlers are API routes whose deps are their wrappers and awaited guards | Router dir, when not `app/` or `src/app/` |
| `manual` | `routes`, `ux_routes` | A YAML file you write | The file, inside the app dir |

Any stack without an adapter works through `openapi_only` if it can export an OpenAPI file, or `manual` if you list its routes. A missing capability makes the tool that needs it refuse `unsupported` and name these two fallbacks. It never reports "no findings".

## The interface

An adapter is a class with an `id`, a set of capabilities, default gate classes, and one method per capability. The types live in `server/gatekeeper_tools/adapters/base.py`.

```python
from gatekeeper_tools.adapters.base import AppCheckout, Cap, Route, UxRoute


class SinatraAdapter:
    id = "sinatra"                                       # lower case, letters, digits, - or _
    capabilities = frozenset({Cap.routes})

    def default_gate_classes(self) -> dict[str, list[str]]:
        # Gate class to dependency names. Names match as case-insensitive globs.
        # The workspace config's gates.classes replaces these.
        return {"auth": ["require_login*"], "plan": ["*paid*", "*plan*"]}

    def routes(self, app: AppCheckout) -> list[Route]:
        # app.dir is a checkout of the PR head or base, app.entry is the config's entry, app.env the command env.
        return [
            Route(method="POST", path="/reports/export", name="export", file="app.rb", line=40, end_line=52,
                  deps=["require_login", "paid_plan"]),
        ]
```

| Capability | Method | Returns |
|---|---|---|
| `routes` | `routes(app)` | Every API route with method, path, name, file and line range, and `deps`: the names of what guards it |
| `openapi` | `openapi(app)` | The OpenAPI document as a dict, read without starting a server |
| `ux_routes` | `ux_routes(app)` | Every page, with dynamic segments written `{name}` |
| `build_plan` | | Reserved. Setup proposes build commands from CI files today |

`gate_check` turns `deps` into gate classes with the config's globs, or the adapter's defaults when the config names none. Then it compares each route with its siblings and replays the gated ones as the free actor. So `deps` must name what actually guards the route: a dependency, decorator, middleware, permission class or security scheme. A check that only a request can decide, such as an overridden permission method, goes in the route's `body_checks`.

Rules an adapter keeps:

- **Read only.** `routes`, `openapi` and `ux_routes` read the checkout. They start no server and write nothing.
- **Never import the reviewed app into the server.** An adapter that needs the framework's own API runs a short script in the app's own interpreter and reads JSON back. `adapters/inapp.py` does this for `fastapi` and `django_drf`: it uses the app's `.venv`, or `uv run` in the app dir.
- **Same answer twice.** Two calls on the same checkout return the same list in the same order.
- **Refuse, do not guess.** Raise `Refused(RefusalCode.unsupported, ...)` or `RefusalCode.bad_input` with a reason the person can act on.

## The contract kit

`gatekeeper_tools.adapters.contract.check(adapter, app)` returns a list of problems. An empty list is a pass. It checks:

- the id's shape, and that every capability is a known one;
- every default gate class has at least one non-empty name;
- `routes()` finds routes in the contract app, with upper-case methods, paths that start with `/`, no empty dependency names, and a file inside the app with a real line range;
- `ux_routes()` finds pages, none listed twice, each with a file inside the app;
- `openapi()` returns a document with paths;
- each method gives the same answer on a second call.

Give the adapter a small fixture app, under about 200 lines, with at least one route that is gated, one sibling that forgot the gate (an ungated paid route), and one lookup by ID without a tenant filter. Then assert the contract passes on it:

```python
from pathlib import Path

from gatekeeper_tools.adapters import contract
from gatekeeper_tools.adapters.base import AppCheckout

from sinatra_gatekeeper import SinatraAdapter


def test_contract():
    app = AppCheckout(dir=Path(__file__).parent / "fixture", entry="app.rb", env={})
    assert contract.check(SinatraAdapter(), app) == []


def test_the_ungated_paid_route_is_listed_without_its_gate():
    routes = {r.path: r for r in SinatraAdapter().routes(AppCheckout(dir=Path(__file__).parent / "fixture", env={}))}
    assert "paid_plan" in routes["/reports/export"].deps
    assert "paid_plan" not in routes["/reports/export.csv"].deps
```

The built-in adapters run the same kit in `server/tests/test_adapters.py` and `server/tests/test_stack_adapters.py`, on the fixture apps in `server/tests/fixtures/`.

## Shipping it

**As a built-in.** Add the module under `server/gatekeeper_tools/adapters/`, register it in `base._builtin()`, add its fixture app and contract test, and open a PR. Built-ins pass the contract in CI on every change.

**As a separate package.** Declare an entry point in the group `gatekeeper.adapters`. The name is the adapter's id, and the target is the class; the server calls it with no arguments.

```toml
[project.entry-points."gatekeeper.adapters"]
sinatra = "sinatra_gatekeeper:SinatraAdapter"
```

Install the package into the tool server's own environment, next to the plugin:

```sh
uv pip install --python <plugin folder>/server/.venv/bin/python sinatra-gatekeeper
```

A plugin update installs a fresh server environment, so install the package again after an update. A built-in id wins over an entry point with the same name.

## Using it in a profile

Name the adapter on the app in `.gatekeeper/config.yml`, with the `entry` it reads and the gate classes your workspace uses:

```yaml
apps:
  api:
    role: backend
    adapters: [sinatra]
    entry: app.rb
    gates:
      classes:
        auth: [require_login]
        plan: [paid_plan, require_subscription]
```

The validate step of `/gatekeeper-setup` loads each adapter the profile names, reports its capabilities, and lists routes through it, so a typo or a broken adapter shows before the first review.
