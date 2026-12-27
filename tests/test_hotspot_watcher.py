"""Unit tests for the cross-platform PC Wi-Fi Hotspot watcher."""
import ipaddress

from scripts.hotspot_watcher import (
    HotspotTracker,
    parse_linux_ip_neigh,
    parse_linux_iw_stations,
    parse_windows_arp,
)


def test_parse_windows_arp_filters_subnet_and_static():
    sample = """
Interface: 192.168.137.1 --- 0x12
  Internet Address      Physical Address      Type
  192.168.137.45        aa-bb-cc-dd-ee-01     dynamic
  192.168.137.99        11-22-33-44-55-66     dynamic
  192.168.137.255       ff-ff-ff-ff-ff-ff     static
  192.168.1.1           00-11-22-33-44-55     dynamic
"""
    net = ipaddress.IPv4Network("192.168.137.0/24")
    clients = parse_windows_arp(sample, subnet=net)
    assert clients == {
        "AA:BB:CC:DD:EE:01": "192.168.137.45",
        "11:22:33:44:55:66": "192.168.137.99",
    }


def test_parse_linux_ip_neigh_and_iw_stations():
    neigh_sample = """
10.42.0.15 dev wlan0 lladdr aa:bb:cc:dd:ee:02 REACHABLE
10.42.0.16 dev wlan0 lladdr aa:bb:cc:dd:ee:03 FAILED
192.168.1.5 dev eth0 lladdr 10:20:30:40:50:60 REACHABLE
"""
    net = ipaddress.IPv4Network("10.42.0.0/24")
    assert parse_linux_ip_neigh(neigh_sample, subnet=net) == {
        "AA:BB:CC:DD:EE:02": "10.42.0.15"
    }

    iw_sample = """
Station aa:bb:cc:dd:ee:02 (on wlan0)
\tinactive time: 120 ms
Station 77:88:99:aa:bb:cc (on wlan0)
\tinactive time: 50 ms
"""
    assert parse_linux_iw_stations(iw_sample) == {
        "AA:BB:CC:DD:EE:02",
        "77:88:99:AA:BB:CC",
    }


def test_hotspot_tracker_grace_period_and_reconnect():
    tracker = HotspotTracker(grace_seconds=60, heartbeat_every=120)

    # t=1000: device connects
    ev1 = tracker.step({"AA:BB:CC:DD:EE:01": "192.168.137.45"}, now=1000)
    assert ev1 == [{"event": "connected", "mac": "AA:BB:CC:DD:EE:01", "ip": "192.168.137.45"}]

    # t=1030: temporarily missing (< 60s grace) -> no false disconnect
    assert tracker.step({}, now=1030) == []

    # t=1050: comes back before grace expires -> still connected, no extra event yet
    assert tracker.step({"AA:BB:CC:DD:EE:01": "192.168.137.45"}, now=1050) == []

    # t=1130: heartbeat_every (120s since last_sent=1000) reached -> emits seen
    ev_seen = tracker.step({"AA:BB:CC:DD:EE:01": "192.168.137.45"}, now=1130)
    assert ev_seen == [{"event": "seen", "mac": "AA:BB:CC:DD:EE:01", "ip": "192.168.137.45"}]

    # t=1200: missing for 70s (>= 60s grace) -> emits disconnected
    ev_disc = tracker.step({}, now=1200)
    assert ev_disc == [{"event": "disconnected", "mac": "AA:BB:CC:DD:EE:01", "ip": "192.168.137.45"}]

    # t=1230: still missing -> does not spam duplicate disconnected
    assert tracker.step({}, now=1230) == []

    # t=1260: reconnects -> emits connected again
    ev_back = tracker.step({"AA:BB:CC:DD:EE:01": "192.168.137.45"}, now=1260)
    assert ev_back == [{"event": "connected", "mac": "AA:BB:CC:DD:EE:01", "ip": "192.168.137.45"}]
