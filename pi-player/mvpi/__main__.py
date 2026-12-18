"""python -m mvpi [config.yaml]   (HA_TOKEN in the environment)"""

import asyncio
import logging
import os
import signal
import sys

from mvpi.agent import Agent, Config


def main() -> None:
    logging.basicConfig(level=os.environ.get("LOG_LEVEL", "INFO").upper(),
                        format="%(asctime)s %(levelname)-7s %(name)s: %(message)s")
    cfg = Config.load(sys.argv[1] if len(sys.argv) > 1 else os.environ.get("MVPI_CONFIG", "/etc/mvpi/config.yaml"))
    agent = Agent(cfg, os.environ.get("HA_TOKEN", ""),
                  mqtt_login=(os.environ.get("MQTT_USER", ""), os.environ.get("MQTT_PASS", "")))

    async def run() -> None:
        task = asyncio.create_task(agent.run())
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGTERM, signal.SIGINT):
            try:
                loop.add_signal_handler(sig, task.cancel)
            except NotImplementedError:
                pass
        try:
            await task
        except asyncio.CancelledError:
            pass

    asyncio.run(run())


if __name__ == "__main__":
    main()
