#!/usr/bin/env python3
"""Cross-platform PC Wi-Fi Hotspot presence watcher (Windows & Linux).

Runs directly on the college PC that hosts the USB/PCIe Wi-Fi Hotspot.
Periodically reads connected hotspot clients (IP + MAC), applies a disconnect
grace period to avoid false alarms during brief Wi-Fi power-save sleep, and
pushes connected / seen / disconnected events to POST /api/network/webhook.

Zero external dependencies (Python 3.10+ standard library only).

Examples:
  # Windows Mobile Hotspot (default subnet 192.168.137.0/24)
  python scripts/hotspot_watcher.py \
      --url https://attendance.your-college.edu.eg/api/network/webhook \
      --secret YOUR_32_CHAR_WEBHOOK_SECRET \
      --subnet 192.168.137.0/24

  # Linux hostapd/nmcli hotspot on wlan0
  python3 scripts/hotspot_watcher.py \
      --url http://127.0.0.1:5000/api/network/webhook \
      --secret YOUR_32_CHAR_WEBHOOK_SECRET \
      --iface wlan0 --subnet 10.42.0.0/24
"""
import argparse
import ipaddress
import json
import logging
import os
import platform
import re
import subprocess
import sys
import time
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from security import normalize_mac  # noqa: E402

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("hotspot_watcher")

ARP_LINE_RE = re.compile(
    r"(\d{1,3}(?:\.\d{1,3}){3})\s+([0-9a-fA-F]{2}(?:[:-][0-9a-fA-F]{2}){5})\s+(\w+)"
)
IP_NEIGH_RE = re.compile(
    r"^(\d{1,3}(?:\.\d{1,3}){3})\s+.*lladdr\s+([0-9a-fA-F:]{17})\s+(\S+)",
    re.IGNORECASE,
)
IW_STATION_RE = re.compile(r"^Station\s+([0-9a-fA-F:]{17})\b", re.IGNORECASE)


def parse_windows_arp(output: str, subnet: ipaddress.IPv4Network | None = None) -> dict[str, str]:
    """Parse `arp -a` output on Windows -> {MAC: IP} for dynamic entries in subnet."""
    clients: dict[str, str] = {}
    for line in output.splitlines():
        m = ARP_LINE_RE.search(line)
        if not m:
            continue
        ip_str, raw_mac, kind = m.group(1), m.group(2), m.group(3).lower()
        if kind == "static":
            continue
        mac = normalize_mac(raw_mac)
        if not mac or mac == "FF:FF:FF:FF:FF:FF":
            continue
        if subnet is not None:
            try:
                if ipaddress.ip_address(ip_str) not in subnet:
                    continue
            except ValueError:
                continue
        clients[mac] = ip_str
    return clients


def parse_linux_ip_neigh(output: str, subnet: ipaddress.IPv4Network | None = None) -> dict[str, str]:
    """Parse `ip neigh show` output on Linux -> {MAC: IP} for active states."""
    active_states = {"REACHABLE", "STALE", "DELAY", "PROBE"}
    clients: dict[str, str] = {}
    for line in output.splitlines():
        m = IP_NEIGH_RE.search(line.strip())
        if not m:
            continue
        ip_str, raw_mac, state = m.group(1), m.group(2), m.group(3).upper()
        if state not in active_states:
            continue
        mac = normalize_mac(raw_mac)
        if not mac:
            continue
        if subnet is not None:
            try:
                if ipaddress.ip_address(ip_str) not in subnet:
                    continue
            except ValueError:
                continue
        clients[mac] = ip_str
    return clients


def parse_linux_iw_stations(output: str) -> set[str]:
    """Parse `iw dev <iface> station dump` -> set of currently associated Wi-Fi MACs."""
    macs: set[str] = set()
    for line in output.splitlines():
        m = IW_STATION_RE.search(line.strip())
        if m:
            mac = normalize_mac(m.group(1))
            if mac:
                macs.add(mac)
    return macs


def _run_cmd(args: list[str], timeout: int = 8) -> str:
    try:
        res = subprocess.run(
            args,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
        return res.stdout or ""
    except Exception as exc:
        log.debug("Command %s failed: %s", args, exc)
        return ""


def discover_clients(subnet: ipaddress.IPv4Network | None, iface: str = "") -> dict[str, str]:
    """Return {MAC: IP} currently connected to the PC hotspot."""
    system = platform.system().lower()
    if system == "windows":
        # Prefer PowerShell Get-NetNeighbor (filters out Failed/Unreachable cleanly), fallback to arp -a
        ps_cmd = (
            "Get-NetNeighbor -AddressFamily IPv4 | "
            "Where-Object { $_.State -in @('Reachable','Stale','Delay','Probe') -and $_.LinkLayerAddress -ne '' } | "
            "ForEach-Object { \"$($_.IPAddress) $($_.LinkLayerAddress) dynamic\" }"
        )
        out = _run_cmd(["powershell", "-NoProfile", "-Command", ps_cmd])
        if not out.strip():
            out = _run_cmd(["arp", "-a"])
        return parse_windows_arp(out, subnet=subnet)

    # Linux: combine `iw station dump` (exact L2 Wi-Fi association) with `ip neigh` (MAC -> IP)
    neigh_cmd = ["ip", "neigh", "show"] + (["dev", iface] if iface else [])
    neigh_map = parse_linux_ip_neigh(_run_cmd(neigh_cmd), subnet=subnet)
    if iface:
        stations = parse_linux_iw_stations(_run_cmd(["iw", "dev", iface, "station", "dump"]))
        if stations:
            return {mac: neigh_map.get(mac, "") for mac in stations}
    return neigh_map


class HotspotTracker:
    """Tracks connected hotspot MACs with a disconnect grace period to prevent false alerts."""

    def __init__(self, grace_seconds: int = 60, heartbeat_every: int = 120):
        self.grace_seconds = max(0, int(grace_seconds))
        self.heartbeat_every = max(15, int(heartbeat_every))
        # mac -> {"ip": str, "last_seen": float, "last_sent": float, "connected": bool}
        self.devices: dict[str, dict] = {}

    def step(self, observed: dict[str, str], now: float | None = None) -> list[dict]:
        cur = now if now is not None else time.time()
        events: list[dict] = []

        for mac, ip_str in observed.items():
            prev = self.devices.get(mac)
            if not prev or not prev["connected"]:
                self.devices[mac] = {
                    "ip": ip_str,
                    "last_seen": cur,
                    "last_sent": cur,
                    "connected": True,
                }
                events.append({"event": "connected", "mac": mac, "ip": ip_str})
            else:
                prev["last_seen"] = cur
                if ip_str:
                    prev["ip"] = ip_str
                if cur - prev["last_sent"] >= self.heartbeat_every:
                    prev["last_sent"] = cur
                    events.append({"event": "seen", "mac": mac, "ip": prev["ip"]})

        for mac, state in list(self.devices.items()):
            if mac in observed or not state["connected"]:
                continue
            if cur - state["last_seen"] >= self.grace_seconds:
                state["connected"] = False
                state["last_sent"] = cur
                events.append({"event": "disconnected", "mac": mac, "ip": state["ip"]})

        return events


def push_events(url: str, secret: str, events: list[dict], timeout: int = 10) -> dict | None:
    if not events:
        return None
    req = urllib.request.Request(
        url,
        data=json.dumps({"events": events}).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "X-Network-Secret": secret,
        },
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def main():
    parser = argparse.ArgumentParser(description="Watch college PC Wi-Fi Hotspot clients and report to attendance server.")
    parser.add_argument(
        "--url",
        default=os.environ.get("ATT_WEBHOOK_URL", "http://127.0.0.1:5000/api/network/webhook"),
        help="Attendance webhook URL (default: $ATT_WEBHOOK_URL or http://127.0.0.1:5000/api/network/webhook)",
    )
    parser.add_argument(
        "--secret",
        default=os.environ.get("ATT_NETWORK_WEBHOOK_SECRET", ""),
        help="Webhook secret matching ATT_NETWORK_WEBHOOK_SECRET",
    )
    parser.add_argument(
        "--subnet",
        default=os.environ.get("ATT_HOTSPOT_SUBNET", "192.168.137.0/24"),
        help="Hotspot CIDR subnet to watch (Windows default: 192.168.137.0/24; Linux nmcli: 10.42.0.0/24)",
    )
    parser.add_argument(
        "--iface",
        default=os.environ.get("ATT_HOTSPOT_IFACE", ""),
        help="Wi-Fi adapter interface name on Linux (e.g. wlan0)",
    )
    parser.add_argument("--interval", type=int, default=15, help="Poll interval in seconds (default: 15)")
    parser.add_argument(
        "--grace",
        type=int,
        default=60,
        help="Seconds a device must be missing before reporting disconnected (default: 60)",
    )
    parser.add_argument("--once", action="store_true", help="Run a single poll and exit")
    args = parser.parse_args()

    if len(args.secret) < 16:
        log.error("Missing or weak --secret (must be at least 16 characters).")
        sys.exit(2)

    subnet = ipaddress.IPv4Network(args.subnet, strict=False) if args.subnet else None
    tracker = HotspotTracker(grace_seconds=args.grace)
    log.info("Hotspot watcher started (%s) subnet=%s iface=%s -> %s", platform.system(), subnet, args.iface or "auto", args.url)

    while True:
        try:
            observed = discover_clients(subnet=subnet, iface=args.iface)
            events = tracker.step(observed)
            if events:
                result = push_events(args.url, args.secret, events)
                log.info("Pushed %d event(s): %s", len(events), result)
        except KeyboardInterrupt:
            log.info("Stopping hotspot watcher.")
            break
        except Exception as exc:
            log.warning("Poll/push error: %s", exc)

        if args.once:
            break
        time.sleep(max(5, args.interval))


if __name__ == "__main__":
    main()
