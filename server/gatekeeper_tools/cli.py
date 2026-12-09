import json
import sys

USAGE = "usage: gatekeeper-tools serve | doctor | install [tool ...] | corpus run <manifest> [--out score.json] | ci-export"


def main() -> None:
    command, args = (sys.argv[1], sys.argv[2:]) if len(sys.argv) > 1 else ("", [])
    if command == "serve" and not args:
        from gatekeeper_tools.server import mcp

        mcp.run("stdio")
    elif command == "doctor" and not args:
        from gatekeeper_tools import doctor

        report = doctor.doctor()
        print(json.dumps(report, indent=1, default=str))
        print(doctor.summary(report), file=sys.stderr)
    elif command == "install":
        install(args)
    elif command == "ci-export" and not args:
        from gatekeeper_tools import cimode, registry

        for run in registry.all_runs():
            print(cimode.export(run))
    elif command == "corpus":
        from gatekeeper_tools import corpus

        sys.exit(corpus.main(args))
    else:
        sys.exit(USAGE)


def install(names: list[str]) -> None:
    """Download, check and unpack tools into the cache. With no names, every tool that has a build for this OS."""
    from gatekeeper_tools import toolcache
    from gatekeeper_tools.model import Refused

    pins = toolcache.lock()
    unknown = sorted(set(names) - set(pins))
    if unknown:
        sys.exit(f"unknown tool(s) {unknown}; the lock names {sorted(pins)}")
    failed = False
    for name in names or [n for n in pins if toolcache.check(n).status is not toolcache.Status.unsupported]:
        try:
            c = toolcache.install(name)
            print(f"{name} {c.version}: {c.status} {c.path}")
        except Refused as exc:
            failed = True
            print(f"{name}: {exc.refusal.code}: {exc.refusal.reason}", file=sys.stderr)
    sys.exit(1 if failed else 0)
