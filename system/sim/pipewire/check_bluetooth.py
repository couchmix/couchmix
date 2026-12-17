"""Probe WirePlumber's local endpoints on a private D-Bus without a radio."""
import asyncio
import os
from pathlib import Path
import subprocess
import tempfile

from dbus_fast import Message, MessageType, Variant
from dbus_fast.aio import MessageBus


SETUP = Path("/repo/console/setup/wireplumber")
ODIN = Path("/repo/image/boards/odin2portal/rootfs/etc")
UUID = "0000110a-0000-1000-8000-00805f9b34fb"


async def check(enabled):
    # The BlueZ interfaces PipeWire needs to discover a powered adapter.
    adapter = {"org.bluez.Adapter1": {"Address": Variant("s", "00:01:02:03:04:05"),
                                      "Powered": Variant("b", True)},
               "org.bluez.Media1": {}}
    objects = {"/org/bluez": {"org.bluez.ProfileManager1": {}}, "/org/bluez/hci0": adapter}
    registrations = []

    def bluez(call):
        if call.message_type != MessageType.METHOD_CALL:
            return
        if call.member == "GetManagedObjects":
            return Message.new_method_return(call, "a{oa{sa{sv}}}", [objects])
        if call.member in ("RegisterApplication", "RegisterEndpoint", "RegisterProfile"):
            registrations.append(call)
        return Message.new_method_return(call)

    bus = await MessageBus().connect()
    bus.add_message_handler(bluez)
    await bus.request_name("org.bluez")
    with tempfile.TemporaryDirectory() as tmp:
        env = dict(os.environ, DBUS_SYSTEM_BUS_ADDRESS=os.environ["DBUS_SESSION_BUS_ADDRESS"],
                   XDG_RUNTIME_DIR=tmp, XDG_CONFIG_HOME=tmp, XDG_STATE_HOME=tmp)
        wp = Path(tmp, "wireplumber/wireplumber.conf.d")
        wp.mkdir(parents=True)
        for conf in SETUP.glob("50-*.conf"):
            (wp / conf.name).symlink_to(conf)
        if enabled:
            (Path(tmp) / "pipewire").symlink_to(ODIN / "pipewire")
        else:
            (wp / "51-couchmix-bt-disabled.conf").symlink_to(SETUP / "51-couchmix-bt-disabled.conf")

        procs = []
        try:
            procs.append(subprocess.Popen(["pipewire"], env=env))
            async with asyncio.timeout(5):
                while not (Path(tmp) / "pipewire-0").is_socket():
                    await asyncio.sleep(.05)
            procs.append(subprocess.Popen(["wireplumber"], env=env))
            # Allow initial D-Bus enumeration, including on the negative path.
            await asyncio.sleep(2)
            status = subprocess.check_output(["wpctl", "settings", "bluetooth.autoswitch-to-headset-profile"],
                                             text=True, env=env, timeout=5)
            assert "Value: false" in status, status
            calls = [m.member for m in registrations]
            assert calls == (["RegisterApplication"] if enabled else []), calls
            if enabled:
                clock = subprocess.check_output(["pw-metadata", "-n", "settings"], text=True, env=env, timeout=5)
                assert "key:'clock.quantum' value:'120'" in clock, clock
                app = registrations[0]
                reply = await asyncio.wait_for(bus.call(Message(
                    destination=app.sender, path=app.body[0],
                    interface="org.freedesktop.DBus.ObjectManager", member="GetManagedObjects")), 5)
                assert reply.message_type == MessageType.METHOD_RETURN, reply.body
                endpoints = {path: props["org.bluez.MediaEndpoint1"]["UUID"].value
                             for path, props in reply.body[0].items()}
                assert endpoints == {f"/MediaEndpoint/A2DPSource/{c}": UUID for c in ("sbc", "aptx")}, endpoints
            await asyncio.sleep(.1)
            assert all(p.poll() is None for p in procs), "Audio service exited unexpectedly"
            print("ok  ", "SBC and aptX playback endpoints only" if enabled else "Bluetooth audio disabled")
        finally:
            for proc in reversed(procs):
                proc.terminate()
                proc.wait(5)
            bus.disconnect()


if __name__ == "__main__":
    asyncio.run(check(True))
    asyncio.run(check(False))
