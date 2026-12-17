from __future__ import annotations

import sys


def main() -> int:
    args = sys.argv[1:]
    if "--self-check" in args:
        from file_manager.diagnostics import write_self_check

        index = args.index("--self-check")
        output_path = args[index + 1] if index + 1 < len(args) else None
        return write_self_check(output_path)
    if "--version" in args:
        from file_manager import APP_NAME, __version__

        if sys.stdout is not None:
            try:
                print(f"{APP_NAME} {__version__}")
            except Exception:
                pass
        return 0
    from file_manager.app import run

    return run(sys.argv)


if __name__ == "__main__":
    raise SystemExit(main())
