"""Command line entry point.

Usage (from custom/importer):
  python3 -m gf_import.cli --config /path/to/import-config.json extract
  python3 -m gf_import.cli --config ... build
  python3 -m gf_import.cli --config ... load [--apply] [--force]
  python3 -m gf_import.cli --config ... dividends [--apply]
  python3 -m gf_import.cli --config ... validate
  python3 -m gf_import.cli --config ... push-cash-flows [--url http://127.0.0.1:3333/analytics]

Paths inside the config are resolved relative to the config file's directory.
Without --apply, load/dividends only perform Ghostfolio's dry run.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / ".deps"))


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="gf_import")
    p.add_argument("--config", required=True)
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("extract")
    sub.add_parser("build")
    lp = sub.add_parser("load")
    lp.add_argument("--apply", action="store_true")
    lp.add_argument("--force", action="store_true")
    dp = sub.add_parser("dividends")
    dp.add_argument("--apply", action="store_true")
    sub.add_parser("validate")
    pp = sub.add_parser("push-cash-flows")
    pp.add_argument("--url", default="http://127.0.0.1:3333/analytics", help="gf-analytics base URL")
    args = p.parse_args(argv)

    cfg_path = Path(args.config).resolve()
    config = json.loads(cfg_path.read_text())
    base = cfg_path.parent

    if args.cmd == "extract":
        from . import extract
        res = extract.run(config, base)
    elif args.cmd == "build":
        from . import build
        res = build.run(config, base)
    elif args.cmd == "load":
        from . import load
        res = load.run(config, base, apply=args.apply, force=args.force)
    elif args.cmd == "dividends":
        from . import dividends
        res = dividends.run(config, base, apply=args.apply)
    elif args.cmd == "push-cash-flows":
        from . import push
        res = push.run(config, base, url=args.url)
    else:
        from . import validate
        res = validate.run(config, base)
    print(json.dumps(res, indent=2, default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
