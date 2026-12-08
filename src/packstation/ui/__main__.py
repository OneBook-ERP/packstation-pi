import argparse
import logging
import sys

from PySide6.QtWidgets import QApplication

from packstation.ui.app import OperatorWindow
from packstation.ui.client import StationClient

DISPLAY_SIZE = (800, 480)


def main(arguments: list[str] | None = None) -> int:
    """Run the operator app against a station service socket."""
    parser = argparse.ArgumentParser(prog="packstation.ui")
    parser.add_argument("--socket", required=True, help="Station service socket path")
    parser.add_argument("--windowed", action="store_true", help="Show in a window, not fullscreen")
    options = parser.parse_args(arguments)
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    application = QApplication(sys.argv[:1])
    client = StationClient(options.socket)
    window = OperatorWindow(client)
    if options.windowed:
        window.resize(*DISPLAY_SIZE)
        window.show()
    else:
        window.showFullScreen()
    client.start()
    return application.exec()


if __name__ == "__main__":
    sys.exit(main())
