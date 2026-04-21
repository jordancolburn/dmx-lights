"""
DMX Art-Net → WebSocket Proxy
==============================
Listens for Art-Net UDP packets from dmx_controller.py (port 6454)
and relays them to the browser simulator via WebSocket (port 6455).

Open dmx_simulator.html in your browser, then run:
  python dmx_proxy.py

Requires: pip install websockets
"""

import asyncio
import socket
import threading
import sys

try:
    import websockets
except ImportError:
    print("Missing dependency: pip install websockets")
    sys.exit(1)

ARTNET_PORT = 6454
WS_PORT     = 6455

# shared latest packet
_latest_packet = None
_clients = set()
_lock = threading.Lock()


def udp_listener():
    """Receive Art-Net UDP packets in a background thread."""
    global _latest_packet
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock.bind(('0.0.0.0', ARTNET_PORT))
    sock.settimeout(1.0)
    print(f"[udp] listening for Art-Net on port {ARTNET_PORT}")
    while True:
        try:
            data, addr = sock.recvfrom(600)
            with _lock:
                _latest_packet = data
        except socket.timeout:
            continue
        except Exception as e:
            print(f"[udp] error: {e}")


async def ws_handler(websocket):
    """Handle a browser WebSocket connection."""
    global _clients
    _clients.add(websocket)
    client_ip = websocket.remote_address[0]
    print(f"[ws] client connected: {client_ip}")
    try:
        await websocket.wait_closed()
    finally:
        _clients.discard(websocket)
        print(f"[ws] client disconnected: {client_ip}")


async def broadcast_loop():
    """Broadcast latest DMX packet to all connected browser clients."""
    global _clients
    while True:
        with _lock:
            pkt = _latest_packet
        if pkt and _clients:
            dead = set()
            for ws in list(_clients):
                try:
                    await ws.send(pkt)
                except Exception:
                    dead.add(ws)
            _clients -= dead
        await asyncio.sleep(1/44)  # ~44fps


async def main():
    # start UDP listener thread
    t = threading.Thread(target=udp_listener, daemon=True)
    t.start()

    print(f"[ws] WebSocket server on ws://localhost:{WS_PORT}")
    print(f"     Open dmx_simulator.html in your browser\n")

    async with websockets.serve(ws_handler, "localhost", WS_PORT):
        await broadcast_loop()


if __name__ == '__main__':
    asyncio.run(main())
