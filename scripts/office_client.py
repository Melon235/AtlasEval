"""Connect the public reference client to an isolated office play process over stdio."""

import argparse
import json
import subprocess
import sys
from pathlib import Path

from atlaseval.office.contract import ADAPTERS, ROUTES, SCENARIOS
from atlaseval.office.controls import exercise
from atlaseval.office.protocols import Client


def interact(reader, writer, route):
    def receive():
        line = reader.readline()
        if not line:
            raise ValueError("office play stopped before returning a result")
        return json.loads(line)

    def exchange(request):
        writer.write(json.dumps(request, ensure_ascii=False) + "\n")
        writer.flush()
        return receive()

    welcome = receive()
    # A real controller would choose actions here from the task and its tool replies.
    # The example does not receive the scenario ID, scorer, state, or expected answer.
    exercise(Client(welcome, exchange), route)
    return receive()["evaluation"]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--case", choices=SCENARIOS, required=True)
    parser.add_argument("--adapter", choices=ADAPTERS, required=True)
    parser.add_argument("--route", choices=ROUTES, default="direct")
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    command = [
        sys.executable,
        "-m",
        "atlaseval",
        "office",
        "play",
        "--case",
        args.case,
        "--adapter",
        args.adapter,
        "--out",
        str(args.out),
    ]
    with subprocess.Popen(
        command,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        encoding="utf-8",
    ) as process:
        try:
            result = interact(process.stdout, process.stdin, args.route)
        except (ValueError, KeyError, BrokenPipeError) as exc:
            print(str(exc), file=sys.stderr)
            return 2
    if process.returncode:
        return process.returncode
    print(json.dumps(result, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
