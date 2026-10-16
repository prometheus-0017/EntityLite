"""
Entity Language Server - Combined entry point.

Runs both the WebSocket LSP server (port 3000) and the FastAPI REST API (port 3001)
concurrently using asyncio.
"""

import asyncio
import logging
import sys
import os

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import websockets
import uvicorn

from server import handler as ws_handler
from api import app as fastapi_app

logging.basicConfig(level=logging.INFO, stream=sys.stderr,
                    format='%(asctime)s [%(levelname)s] %(message)s')
logger = logging.getLogger("entity-main")

WS_HOST = "127.0.0.1"
WS_PORT = 3000
API_HOST = "127.0.0.1"
API_PORT = 3001


async def run_websocket_server():
    logger.info(f"Starting WebSocket LSP server on ws://{WS_HOST}:{WS_PORT}")
    async with websockets.serve(ws_handler, WS_HOST, WS_PORT):
        await asyncio.Future()


async def run_api_server():
    logger.info(f"Starting FastAPI REST server on http://{API_HOST}:{API_PORT}")
    config = uvicorn.Config(fastapi_app, host=API_HOST, port=API_PORT, log_level="info")
    server = uvicorn.Server(config)
    await server.serve()


async def main():
    logger.info("Entity Language Server starting...")
    await asyncio.gather(
        run_websocket_server(),
        run_api_server(),
    )


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        logger.info("Shutting down...")
