import importlib.machinery
import importlib.util
import os
import unittest
from unittest import mock

BIN = os.path.join(os.path.dirname(__file__), "..", "bin")
SCRIPT = os.path.join(BIN, "buds")
if not os.path.exists(SCRIPT):  # chezmoi source name
    SCRIPT = os.path.join(BIN, "executable_buds")

loader = importlib.machinery.SourceFileLoader("buds_script", SCRIPT)
spec = importlib.util.spec_from_loader("buds_script", loader)
buds = importlib.util.module_from_spec(spec)
loader.exec_module(buds)

PATH = "/org/bluez/hci0/dev_C4_77_64_28_71_16"


class FakeReply:
    def __init__(self, value):
        self.value = value

    def unpack(self):
        return self.value


class FakeBus:
    """Records BlueZ method calls; GetManagedObjects returns one Buds device."""

    def __init__(self, connected):
        self.connected = connected
        self.calls = []

    def register_object(self, *args):
        return 1

    def signal_subscribe(self, *args):
        return 1

    def call_sync(self, name, path, iface, method, *args):
        self.calls.append(method)
        if method == "GetManagedObjects":
            dev = {"Name": "Buds3 Pro", "Address": "C4:77:64:28:71:16",
                   "Connected": self.connected, "Paired": True}
            return FakeReply(({PATH: {"org.bluez.Device1": dev}},))
        return None

    def call(self, name, path, iface, method, params, reply_type, flags, timeout,
             cancellable, callback, user_data):
        if method == "ConnectProfile":
            self.calls.append((method, params.unpack()[0]))
        elif method == "Disconnect":
            self.calls.append((method, path))
        else:
            self.calls.append(method)
        if callback:
            callback(self, None, user_data)

    def call_finish(self, result):
        return None


def props_changed(connected):
    return buds.GLib.Variant("(sa{sv}as)", (
        "org.bluez.Device1", {"Connected": buds.GLib.Variant("b", connected)}, []))


def run_now(func, *args):
    func(*args)
    return 1


class CycleTest(unittest.TestCase):
    def make_link(self, connected):
        bus = FakeBus(connected)
        with mock.patch.object(buds.Gio, "bus_get_sync", return_value=bus):
            link = buds.Link("", lambda state: None)
        self.addCleanup(link._clear, "timeout")
        self.addCleanup(link._clear, "retry")
        return bus, link

    def profiles(self, calls):
        return [c[1] for c in calls if isinstance(c, tuple) and c[0] == "ConnectProfile"]

    def assert_audio_then_spp(self, calls):
        # Device1.Connect follows the last-used bearer (LE for these buds),
        # which never carries SPP. A2DP first brings up BR/EDR with an audio
        # profile on it; the buds drop a BR/EDR link that carries SPP alone
        # after about 30 s.
        self.assertNotIn("Connect", calls)
        self.assertEqual(self.profiles(calls), [buds.A2DP_SINK_UUID, buds.SPP_UUID])

    def test_passive_cycle_leaves_disconnected_buds_alone(self):
        # Paging the buds pulls them away from whatever host they are using.
        bus, link = self.make_link(connected=False)
        link._cycle()
        self.assertEqual(self.profiles(bus.calls), [])

    def test_passive_cycle_opens_control_on_connected_buds(self):
        bus, link = self.make_link(connected=True)
        link._cycle()
        self.assert_audio_then_spp(bus.calls)

    def test_connect_brings_up_disconnected_buds(self):
        bus, link = self.make_link(connected=False)
        link.connect()
        self.assert_audio_then_spp(bus.calls)

    def test_connect_command_brings_up_disconnected_buds(self):
        bus, link = self.make_link(connected=False)
        link.command("connect")
        self.assert_audio_then_spp(bus.calls)

    def test_retry_after_lost_link_is_passive(self):
        bus, link = self.make_link(connected=False)
        link.connect()
        link._fail("link_lost")
        bus.calls.clear()
        link._cycle()
        self.assertEqual(self.profiles(bus.calls), [])

    def test_buds_connecting_to_this_host_open_control(self):
        bus, link = self.make_link(connected=False)
        link._cycle()
        bus.connected = True
        bus.calls.clear()
        with mock.patch.object(buds.GLib, "idle_add", side_effect=run_now):
            link._on_props(None, buds.BLUEZ, PATH, "org.freedesktop.DBus.Properties",
                           "PropertiesChanged", props_changed(True))
        self.assert_audio_then_spp(bus.calls)

    def test_buds_disconnecting_do_not_trigger_a_cycle(self):
        bus, link = self.make_link(connected=False)
        link._cycle()
        bus.calls.clear()
        with mock.patch.object(buds.GLib, "idle_add", side_effect=run_now):
            link._on_props(None, buds.BLUEZ, PATH, "org.freedesktop.DBus.Properties",
                           "PropertiesChanged", props_changed(False))
        self.assertEqual(bus.calls, [])
    def test_disconnect_releases_the_buds(self):
        bus, link = self.make_link(connected=True)
        states = []
        link.on_line = states.append
        link._cycle()
        bus.calls.clear()
        link.command("disconnect")
        self.assertIn(("Disconnect", PATH), bus.calls)
        self.assertEqual(states[-1], {"connected": False})
        self.assertIsNone(link.retry)


if __name__ == "__main__":
    unittest.main()
