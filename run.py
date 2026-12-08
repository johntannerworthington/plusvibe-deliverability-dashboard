"""Everything in one go: read PlusVibe, check the domains, work out the dashboard, open it.

Run:  python3 run.py                       every workspace your key can see
      python3 run.py "Workspace name"      only that workspace (repeat for more)
      python3 run.py --no-serve            steps 1 to 3 only, for a scheduled daily run
      python3 run.py --skip-checks         leave out step 2 (the DNS lookups) this time

Other options are passed on to the step that takes them: --full-inbox (step 1), --limit N (step 2),
--port N and --no-open (step 4).

The four steps are four scripts in this folder. Each can be run by itself:
  1  refresh.py           reads PlusVibe into out/deliverability.db
  2  check_domains.py     looks up sending and recipient domains in public records
  3  build_dashboard.py   writes out/dashboard.json
  4  serve.py             shows the page on this computer
"""
import os
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))


def step(number, title, script, args):
    print(f"\n=== Step {number} of 4: {title} ===", flush=True)
    started = time.time()
    code = subprocess.call([sys.executable, os.path.join(HERE, script)] + args, cwd=HERE)
    if code:
        sys.exit(f"\nStep {number} ({script}) stopped with the message above. Nothing after it was run.")
    took = time.time() - started
    print(f"(step {number} took {int(took // 60)} min {int(took % 60)} s)" if took >= 60 else f"(step {number} took {int(took)} s)", flush=True)


def main():
    if sys.version_info < (3, 8):
        sys.exit("This needs Python 3.8 or newer. You have " + sys.version.split()[0] + ".")
    args = sys.argv[1:]
    known = {"--no-serve", "--skip-checks", "--full-inbox", "--limit", "--port", "--no-open"}
    wrong = [a for a in args if a.startswith("--") and a not in known]
    if wrong:
        sys.exit(f"Unknown option {', '.join(wrong)}. The options are: {', '.join(sorted(known))}.")
    values = {}                                   # the number that follows --limit or --port
    for flag in ("--limit", "--port"):
        if flag in args:
            i = args.index(flag)
            if i + 1 >= len(args) or not args[i + 1].isdigit():
                sys.exit(f"Give a number after {flag}.")
            values[flag] = args[i + 1]
            del args[i:i + 2]
    workspaces = [a for a in args if not a.startswith("--")]

    step(1, "reading PlusVibe (read only)", "refresh.py", workspaces + (["--full-inbox"] if "--full-inbox" in args else []))
    if "--skip-checks" in args:
        print("\n=== Step 2 of 4: skipped (--skip-checks) ===", flush=True)
    else:
        step(2, "checking domains in public records", "check_domains.py", ["--limit", values["--limit"]] if "--limit" in values else [])
    step(3, "working out the dashboard", "build_dashboard.py", [])
    if "--no-serve" in args:
        print("\nDone. To look at it: python3 serve.py")
        return
    print("\n=== Step 4 of 4: opening the dashboard ===", flush=True)
    serve = [sys.executable, os.path.join(HERE, "serve.py")] + (["--port", values["--port"]] if "--port" in values else []) \
        + (["--no-open"] if "--no-open" in args else [])
    try:
        sys.exit(subprocess.call(serve, cwd=HERE))
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
