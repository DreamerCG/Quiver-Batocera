#!/usr/bin/python3
"""Expose the right stick as a virtual mouse while a Quiver game runs."""
from __future__ import annotations

import glob
import os
import select
import signal
import sys
import time

try:
    from evdev import AbsInfo, InputDevice, UInput, ecodes
except ImportError as error:
    print(f"[Quiver Mouse] module evdev indisponible: {error}", file=sys.stderr)
    raise SystemExit(1)


def _controller():
    candidates = []
    for path in sorted(glob.glob("/dev/input/event*")):
        try:
            device = InputDevice(path)
            capabilities = device.capabilities(absinfo=True)
            axes = {code: info for code, info in capabilities.get(ecodes.EV_ABS, [])}
            keys = set(capabilities.get(ecodes.EV_KEY, []))
            if not keys:
                device.close()
                continue
            if ecodes.ABS_RX in axes and ecodes.ABS_RY in axes:
                candidates.insert(0, (device, axes, ecodes.ABS_RX, ecodes.ABS_RY))
            elif ecodes.ABS_X in axes and ecodes.ABS_Y in axes:
                candidates.append((device, axes, ecodes.ABS_X, ecodes.ABS_Y))
            else:
                device.close()
        except (OSError, PermissionError):
            continue
    if not candidates:
        return None
    selected = candidates[0]
    for device, _axes, _x, _y in candidates[1:]:
        device.close()
    return selected


def _normalize(value: int, info: AbsInfo) -> float:
    midpoint = (info.min + info.max) / 2
    half_range = max((info.max - info.min) / 2, 1)
    result = max(-1.0, min(1.0, (value - midpoint) / half_range))
    deadzone = 0.18
    if abs(result) <= deadzone:
        return 0.0
    return (1 if result > 0 else -1) * (abs(result) - deadzone) / (1 - deadzone)


def main() -> int:
    selected = _controller()
    if selected is None:
        print("[Quiver Mouse] aucune manette avec axes analogiques trouvee", file=sys.stderr)
        return 1
    device, axes, x_axis, y_axis = selected
    speed = max(1.0, min(float(os.environ.get("QUIVER_JOYSTICK_MOUSE_SPEED", "14")), 60.0))
    mouse = None
    try:
        mouse = UInput(
            events={
                ecodes.EV_REL: [ecodes.REL_X, ecodes.REL_Y],
                ecodes.EV_KEY: [ecodes.BTN_LEFT, ecodes.BTN_RIGHT],
            },
            name="Quiver Joystick Mouse",
        )
        x_value = _normalize(axes[x_axis].value, axes[x_axis])
        y_value = _normalize(axes[y_axis].value, axes[y_axis])
        print(
            f"[Quiver Mouse] controleur={device.name!r}, axe=right-stick, vitesse={speed:g}",
            file=sys.stderr,
            flush=True,
        )
        while True:
            ready, _, _ = select.select([device.fd], [], [], 0.02)
            if ready:
                for event in device.read():
                    if event.type == ecodes.EV_ABS:
                        if event.code == x_axis:
                            x_value = _normalize(event.value, axes[x_axis])
                        elif event.code == y_axis:
                            y_value = _normalize(event.value, axes[y_axis])
                    elif event.type == ecodes.EV_KEY:
                        if event.code == ecodes.BTN_SOUTH:
                            mouse.write(ecodes.EV_KEY, ecodes.BTN_LEFT, event.value)
                            mouse.syn()
                        elif event.code == ecodes.BTN_EAST:
                            mouse.write(ecodes.EV_KEY, ecodes.BTN_RIGHT, event.value)
                            mouse.syn()
            if x_value or y_value:
                mouse.write(ecodes.EV_REL, ecodes.REL_X, round(x_value * speed))
                mouse.write(ecodes.EV_REL, ecodes.REL_Y, round(y_value * speed))
                mouse.syn()
                time.sleep(0.02)
    except (OSError, ValueError) as error:
        print(f"[Quiver Mouse] erreur: {error}", file=sys.stderr, flush=True)
        return 1
    finally:
        if mouse is not None:
            mouse.close()
        device.close()


if __name__ == "__main__":
    raise SystemExit(main())
