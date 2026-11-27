#!/usr/bin/env python3
"""Find and decode the MetaTrader 5 *terminal* journal inside a wine prefix.

usage: mt5log.py <wineprefix> [tail] [--json]

MT5 writes two logs under ".../MetaTrader 5/logs/":
  - <YYYYMMDD>.log    the terminal journal  <- the one we want
  - metaeditor.log    the MetaEditor journal (UTF-16, never the trade log)
Picking the wrong one silently hides every login result, so filter it out and
decode UTF-16 vs UTF-8 by content, not by assumption.
"""
import glob
import json
import os
import sys


def decode(raw: bytes) -> str:
    if raw[:2] in (b"\xff\xfe", b"\xfe\xff"):
        return raw.decode("utf-16", errors="ignore")
    if raw and raw.count(b"\x00") > max(4, len(raw) // 8):
        return raw.decode("utf-16-le", errors="ignore")
    return raw.decode("utf-8", errors="ignore")


def collect(prefix: str, tail: int):
    dirs = glob.glob(prefix + "/drive_c/**/logs", recursive=True)
    all_files, terminal_logs = [], []
    for d in dirs:
        for f in sorted(os.listdir(d)):
            p = os.path.join(d, f)
            if not os.path.isfile(p):
                continue
            all_files.append({"path": p, "size": os.path.getsize(p)})
            if f.lower().endswith(".log") and f.lower() != "metaeditor.log":
                terminal_logs.append(p)
    terminal_logs.sort(key=os.path.getmtime, reverse=True)

    term = glob.glob(prefix + "/drive_c/**/terminal64.exe", recursive=True)
    out = {
        "terminal_found": bool(term),
        "terminal_path": term[0] if term else None,
        "log_dirs": dirs,
        "all_log_files": all_files,
        "terminal_log": terminal_logs[0] if terminal_logs else None,
        "journal_found": bool(terminal_logs),
        "journal": [],
        "hits": [],
    }
    if terminal_logs:
        lines = decode(open(terminal_logs[0], "rb").read()).splitlines()
        out["journal"] = lines[-tail:]
        keys = ("login", "authorized", "connected", "account", "invalid",
                "denied", "trial", "password", "server", "no connection",
                "access point", "network")
        out["hits"] = [l for l in lines if any(k in l.lower() for k in keys)][-60:]
    return out


def main():
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    if not args:
        print(__doc__)
        return 2
    prefix = args[0]
    tail = int(args[1]) if len(args) > 1 and args[1].isdigit() else 120
    data = collect(prefix, tail)
    if "--json" in sys.argv:
        print(json.dumps(data, indent=2))
        return 0
    if not data["journal_found"]:
        print("NO TERMINAL JOURNAL FOUND. Log files present:")
        for f in data["all_log_files"]:
            print(f"   {f['size']:>9}  {f['path']}")
        return 1
    print(f"terminal: {data['terminal_path']}")
    print(f"journal : {data['terminal_log']}\n")
    for line in data["journal"]:
        print(line)
    return 0


if __name__ == "__main__":
    sys.exit(main())
