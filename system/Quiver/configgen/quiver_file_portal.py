#!/usr/bin/python3
"""Minimal file chooser portal for systems without xdg-desktop-portal."""
from __future__ import annotations

import os
import re
import subprocess
import sys
import threading
from pathlib import Path

import dbus
import dbus.lowlevel
import dbus.service
from dbus.mainloop.glib import DBusGMainLoop
from gi.repository import GLib

NAME = "org.freedesktop.portal.Desktop"
OBJECT = "/org/freedesktop/portal/desktop"
CHOOSER = "org.freedesktop.portal.FileChooser"
REQUEST = "org.freedesktop.portal.Request"
ZENITY = Path("/userdata/system/Quiver/bin/zenity-compat/zenity")


class FileChooser(dbus.service.Object):
    def __init__(self, bus: dbus.SessionBus, name: dbus.service.BusName):
        super().__init__(name, OBJECT)
        self.bus = bus

    @dbus.service.method(CHOOSER, in_signature="ssa{sv}", out_signature="o", sender_keyword="sender")
    def OpenFile(self, parent, title, options, sender=None):
        token = str(options.get("handle_token", ""))
        if not sender or not re.fullmatch(r"[A-Za-z0-9_]+", token):
            raise dbus.exceptions.DBusException("Invalid portal request token or sender")
        sender_path = str(sender).lstrip(":").replace(".", "_")
        request = f"{OBJECT}/request/{sender_path}/{token}"
        GLib.idle_add(self._open, request, str(sender), str(parent), str(title), options)
        return dbus.ObjectPath(request)

    def _open(self, request, sender, parent, title, options):
        try:
            args = self._arguments(parent, title, options)
        except (TypeError, ValueError, OverflowError) as error:
            print(f"[Quiver Portal] options invalides : {error}", file=sys.stderr, flush=True)
            self._respond(request, sender, 2, [])
            return False
        thread = threading.Thread(
            target=self._run, args=(request, sender, args), daemon=True
        )
        thread.start()
        return False

    @staticmethod
    def _arguments(parent, title, options):
        args = [str(ZENITY), "--file-selection", "--separator=\n"]
        if title:
            args.append(f"--title={title}")
        if options.get("directory", False):
            args.append("--directory")
        if options.get("multiple", False):
            args.append("--multiple")
        if parent.startswith("x11:") and parent[4:]:
            args.extend(["--modal", "--attach", parent[4:]])
        current_folder = options.get("current_folder")
        if current_folder:
            folder = os.fsdecode(bytes(current_folder).rstrip(b"\0"))
            if os.path.isdir(folder):
                args.append(f"--filename={folder.rstrip('/')}/")
        for label, entries in options.get("filters", []):
            patterns = [str(pattern) for kind, pattern in entries if int(kind) == 0]
            if patterns:
                args.append(f"--file-filter={str(label).replace('|', '/')} | {' '.join(patterns)}")
        return args

    def _run(self, request, sender, args):
        try:
            completed = subprocess.run(args, capture_output=True, text=True, errors="replace", check=False)
        except OSError as error:
            print(f"[Quiver Portal] sélecteur impossible : {error}", file=sys.stderr, flush=True)
            GLib.idle_add(self._respond, request, sender, 2, [])
            return
        paths = completed.stdout.splitlines()
        if completed.returncode == 0 and paths and all(Path(path).is_absolute() for path in paths):
            GLib.idle_add(self._respond, request, sender, 0, paths)
        elif completed.returncode == 1:
            GLib.idle_add(self._respond, request, sender, 1, [])
        else:
            print(
                f"[Quiver Portal] sélecteur échoué : code {completed.returncode} : {completed.stderr.strip()}",
                file=sys.stderr, flush=True,
            )
            GLib.idle_add(self._respond, request, sender, 2, [])

    def _respond(self, request, sender, code, paths):
        results = dbus.Dictionary(signature="sv")
        if code == 0:
            results["uris"] = dbus.Array(
                [Path(path).as_uri() for path in paths], signature="s", variant_level=1
            )
        message = dbus.lowlevel.SignalMessage(request, REQUEST, "Response")
        message.set_destination(sender)
        message.append(dbus.UInt32(code), results, signature="ua{sv}")
        self.bus.send_message(message)
        return False


def main() -> int:
    DBusGMainLoop(set_as_default=True)
    bus = dbus.SessionBus()
    daemon = dbus.Interface(
        bus.get_object("org.freedesktop.DBus", "/org/freedesktop/DBus"),
        "org.freedesktop.DBus",
    )
    if bus.name_has_owner(NAME) or NAME in daemon.ListActivatableNames():
        print("existing", flush=True)
        return 0
    try:
        name = dbus.service.BusName(NAME, bus=bus, do_not_queue=True)
    except dbus.exceptions.NameExistsException:
        print("existing", flush=True)
        return 0
    chooser = FileChooser(bus, name)
    print("ready", flush=True)
    GLib.MainLoop().run()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
