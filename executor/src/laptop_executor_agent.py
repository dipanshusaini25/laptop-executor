import os
import sys

import uvicorn
import agent


HOST = "127.0.0.1"
PORT = 8765


def prepare_hidden_console_streams():
    # PyInstaller --noconsole can make stdout/stderr None.
    # Uvicorn logging expects real stream objects.
    if sys.stdout is None:
        sys.stdout = open(
            os.devnull,
            "w",
            encoding="utf-8"
        )

    if sys.stderr is None:
        sys.stderr = open(
            os.devnull,
            "w",
            encoding="utf-8"
        )


def main():
    prepare_hidden_console_streams()

    uvicorn.run(
        agent.app,
        host=HOST,
        port=PORT,
        log_level="warning",
        access_log=False,
    )


if __name__ == "__main__":
    main()