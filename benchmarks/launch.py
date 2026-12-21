"""Start the LAN coordinator and open its host console once it is listening."""
import argparse
import asyncio
import webbrowser

import uvicorn

class DesktopServer(uvicorn.Server):
    async def startup(self, sockets=None):
        from benchmarks import lan_probe

        await super().startup(sockets=sockets)
        if not self.started or self.should_exit:
            return
        url = lan_probe.issue_launch_url(self.config.port)
        try:
            if await asyncio.to_thread(webbrowser.open_new_tab, url):
                return
        except (OSError, webbrowser.Error):
            pass
        lan_probe.launch_ticket = None
        print(f"Open http://127.0.0.1:{self.config.port}/host and enter the terminal host token.")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=8001)
    parser.add_argument("--no-browser", action="store_true")
    args = parser.parse_args()
    if not 1 <= args.port <= 65535:
        parser.error("Port must be between 1 and 65535")

    from apps.coordinator.server import app

    server = uvicorn.Server if args.no_browser else DesktopServer
    config = uvicorn.Config(app, host="0.0.0.0", port=args.port,
                            proxy_headers=False, ws_max_size=1048576, workers=1)
    server(config).run()


if __name__ == "__main__":
    main()
