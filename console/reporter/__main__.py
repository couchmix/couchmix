"""Run as the console user, alongside the launcher and supervisor."""
import argparse
import asyncio
import os
from pathlib import Path

from .config import CONSOLE_DSN
from .service import Reporter


def arg_parser():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--results", type=Path, default=Path.home() / "couchmix/results")
    parser.add_argument("--runtime-dir", type=Path, default=os.getenv("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}"))
    return parser


def main():
    args = arg_parser().parse_args()
    os.umask(0o077)
    reporter = Reporter(args.results, args.runtime_dir, os.getenv("COUCHMIX_REPORT_DSN", CONSOLE_DSN))
    asyncio.run(reporter.run())


if __name__ == "__main__":
    main()
