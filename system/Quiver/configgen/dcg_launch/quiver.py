
from __future__ import annotations

import configparser
import logging
import os
import shlex
import shutil
import subprocess
import sys
from pathlib import Path

from batocera_common.dataclasses import cached_dataclass, cached_property
from batocera_launch.devices.controller import generate_sdl_game_controller_config
from batocera_launch.command import Command
from batocera_launch.emulator import Emulator
from batocera_launch.types import HotkeysContext
from quiver_cache import clear_game_cache
from quiver_launcher import force_launcher_if_missing, log_launcher_status
from quiver_zenity import enable_zenity_compat

_logger = logging.getLogger(__name__)

QUIVER_CONFIG_ROOT = Path("/userdata/system/configs/Quiver")
QUIVER_PRELOAD_ROOT = Path("/userdata/system/Quiver/preload")
QUIVER_LIB_ROOT = Path("/userdata/system/Quiver/lib")
QUIVER_WINE = Path("/userdata/system/Quiver/bin/quiver-wine")


def _read_quiver_file(rom: Path) -> configparser.ConfigParser:
    parser = configparser.ConfigParser(interpolation=None)

    try:
        with rom.open("r", encoding="utf-8") as file:
            parser.read_file(file)
    except (OSError, configparser.Error) as error:
        raise RuntimeError(
            f"Impossible de lire le fichier Quiver {rom}: {error}"
        ) from error

    return parser


def _is_enabled(value: str) -> bool:
    return value.strip().lower() in ("on", "1", "true", "yes")


def _safe_name(value: str) -> str:
    result = "".join(
        char if char.isalnum() or char in "-_." else "_"
        for char in value
    ).strip(".")

    return result or "game"


def _run_prelaunch(
    parser: configparser.ConfigParser,
    name: str,
    workdir: Path,
    env: dict[str, str],
) -> None:
    command = parser.get("Prelaunch", "command", fallback="").strip()
    if not command:
        return

    marker_name = parser.get(
        "Prelaunch", "marker", fallback="quiver.marker"
    ).strip() or "quiver.marker"

    game_directory = parser.get(
        "Roms", "game_directory", fallback=""
    ).strip()
    marker = Path(marker_name).expanduser()
    if not marker.is_absolute():
        if not game_directory:
            raise RuntimeError(
                f"{name} : Prelaunch.marker relatif mais game_directory est absent"
            )
        marker = Path(game_directory).expanduser() / marker
    marker = marker.resolve()

    if marker.is_file():
        print(
            f"[Quiver] prelaunch ignoré : marqueur déjà présent : {marker}",
            file=sys.stderr,
            flush=True,
        )
        return
    if marker.exists():
        raise RuntimeError(
            f"{name} : le marqueur prelaunch n'est pas un fichier : {marker}"
        )

    try:
        command_parts = shlex.split(command)
    except ValueError as error:
        raise RuntimeError(
            f"{name} : commande prelaunch mal formée : {error}"
        ) from error
    if not command_parts:
        raise RuntimeError(f"{name} : commande prelaunch vide")

    print(
        f"[Quiver] exécution prelaunch : {command_parts!r}",
        file=sys.stderr,
        flush=True,
    )
    try:
        result = subprocess.run(
            command_parts,
            cwd=workdir,
            env=env,
            check=False,
            capture_output=True,
            text=True,
            errors="replace",
        )
    except OSError as error:
        raise RuntimeError(
            f"{name} : impossible d'exécuter le prelaunch : {error}"
        ) from error
    if result.returncode != 0:
        output = "\n".join(
            value.strip()
            for value in (
                getattr(result, "stdout", ""),
                getattr(result, "stderr", ""),
            )
            if value and value.strip()
        )
        if output:
            print(
                f"[Quiver] sortie prelaunch :\n{output}",
                file=sys.stderr,
                flush=True,
            )
        raise RuntimeError(
            f"{name} : échec du prelaunch (code {result.returncode})"
        )

    if marker.exists() and not marker.is_file():
        raise RuntimeError(
            f"{name} : le prelaunch a créé un marqueur invalide : {marker}"
        )
    try:
        marker.parent.mkdir(parents=True, exist_ok=True)
        marker.touch(exist_ok=True)
    except OSError as error:
        raise RuntimeError(
            f"{name} : prelaunch réussi mais impossible de créer "
            f"le marqueur {marker}: {error}"
        ) from error
    print(
        f"[Quiver] prelaunch terminé, marqueur créé : {marker}",
        file=sys.stderr,
        flush=True,
    )


def _resolve_executable(value: str, workdir: Path) -> Path:
    executable = Path(value).expanduser()

    if not executable.is_absolute():
        executable = workdir / executable

    executable = executable.resolve()

    # Le fichier exact existe : comportement habituel.
    if executable.is_file():
        return executable

    if any(character in executable.name for character in "*?["):
        candidates = sorted(
            path.resolve()
            for path in executable.parent.glob(executable.name)
            if path.is_file()
        )

        if candidates:
            selected = max(candidates, key=lambda path: path.stat().st_mtime_ns)
            _logger.info(
                "Exécutable le plus récemment modifié correspondant au motif %s : %s",
                executable.name,
                selected.name,
            )
            return selected

        return executable

    # Si l'exécutable attendu est une AppImage, rechercher
    # automatiquement une version mise à jour dans le dossier du jeu.
    if executable.suffix.lower() == ".appimage":
        candidates = sorted(
            path.resolve()
            for path in executable.parent.glob("*.AppImage")
            if path.is_file()
        )

        if len(candidates) == 1:
            _logger.info(
                "AppImage introuvable (%s), utilisation de la version disponible : %s",
                executable.name,
                candidates[0].name,
            )
            return candidates[0]

        if len(candidates) > 1:
            # Privilégier les fichiers partageant le préfixe du nom attendu.
            prefix = executable.name.split("-v", 1)[0]
            matching = [
                path for path in candidates
                if path.name.startswith(prefix)
            ]

            if len(matching) == 1:
                _logger.info(
                    "AppImage introuvable (%s), utilisation de : %s",
                    executable.name,
                    matching[0].name,
                )
                return matching[0]

    return executable


@cached_dataclass
class Quiver(Emulator):

    @cached_property
    def hotkeygen_context(self) -> HotkeysContext:
        return {
            "name": "quiver",
            "keys": {
                "exit": "KEY_ESC",
                "coin": "KEY_5",
            },
        }

    async def configure(self) -> Command:
        rom = Path(self.rom)

        if not rom.is_file():
            raise RuntimeError(f"Fichier .quiver introuvable : {rom}")

        parser = _read_quiver_file(rom)

        # Identité du jeu.
        name = parser.get(
            "Game", "name", fallback=rom.stem
        ).strip()

        folder = parser.get(
            "Game", "Folder", fallback=rom.stem
        ).strip()

        # Launcher : nouveau format [Launcher],
        # ancien format [Game].
        game_path = parser.get(
            "Launcher", "path",
            fallback=parser.get("Game", "path", fallback="")
        ).strip()

        executable_name = parser.get(
            "Launcher", "executable",
            fallback=parser.get("Game", "executable", fallback="")
        ).strip()

        working_directory = parser.get(
            "Launcher", "working_directory",
            fallback=parser.get("Game", "working_directory", fallback="")
        ).strip()

        if not working_directory:
            working_directory = game_path

        arguments = parser.get(
            "Launcher", "args",
            fallback=parser.get("Game", "args", fallback="")
        ).strip()
        launcher_arguments = parser.get(
            "Launcher", "launcher_args", fallback=""
        ).strip()

        environment = parser.get("Launcher", "env", fallback="").strip()

        joystick_mouse = _is_enabled(
            parser.get("Launcher", "joystick_mouse", fallback="off")
        ) or _is_enabled(self.config.get("JOYSTICK_MOUSE", "off"))
        hide_mouse = _is_enabled(
            parser.get("Launcher", "hide_mouse", fallback="off")
        )
        joystick_mouse_speed = parser.get(
            "Launcher", "joystick_mouse_speed", fallback="14"
        ).strip()

        # Configuration : nouveau format [Config],
        # ancien format [Game].
        setting_file = parser.get(
            "Config", "setting_file",
            fallback=parser.get("Game", "setting_file", fallback="")
        ).strip()

        setting_file2 = parser.get("Config", "setting_file2", fallback="").strip()

        preload_file = parser.get(
            "Config", "preload_file",
            fallback=parser.get("Game", "preload_file", fallback="")
        ).strip()

        preload_file2 = parser.get("Config", "preload_file2", fallback="").strip()

        # Mode et runner restent dans [Game].
        mode = parser.get(
            "Game", "mode", fallback="auto"
        ).strip().lower()

        runner = parser.get(
            "Game", "runner", fallback=""
        ).strip()

        # Runner choisi dans les options EmulationStation.
        feature_runner = self.config.get("wine-runner", "").strip()

        if not runner and feature_runner:
            if feature_runner.lower() not in ("auto", "default", "none"):
                runner = feature_runner

        # Compatibilité avec l'ancien format [Launch].
        # Le nouveau format utilise [Launcher].
        try:
            launch_command = parser.get(
                "Launcher", "command",
                fallback=parser.get("Launch", "command", fallback="")
            ).strip()

            app_args = shlex.split(arguments)
            launcher_app_args = shlex.split(launcher_arguments)

            launch_parts = (
                shlex.split(launch_command) if launch_command else []
            )

        except ValueError as error:
            raise RuntimeError(
                f"{name} : arguments mal formés dans {rom}: {error}"
            ) from error

        # Vérification du répertoire de travail.
        if not working_directory:
            raise RuntimeError(
                f"{name} : le paramètre path est absent dans {rom}"
            )

        workdir = Path(working_directory).expanduser().resolve()

        if not workdir.is_dir():
            raise RuntimeError(
                f"{name} : dossier de travail introuvable : {workdir}"
            )

        force_launcher = force_launcher_if_missing(parser, workdir)

        if not executable_name:
            raise RuntimeError(
                f"{name} : le paramètre executable est absent dans {rom}"
            )

        executable = _resolve_executable(executable_name, workdir)

        # Compatibilité avec l'ancien format :
        # executable=/chemin/vers/wine
        # args="/chemin/vers/jeu.exe" --play
        legacy_wine = (
            executable.name.lower() in ("wine", "wine64")
            and bool(app_args)
            and app_args[0].lower().endswith(".exe")
        )

        if legacy_wine:
            old_wine = executable
            executable = _resolve_executable(app_args.pop(0), workdir)

            # Déduire le nom du runner du chemin.
            if not runner:
                try:
                    if old_wine.parent.name == "bin":
                        runner = old_wine.parent.parent.name
                except (OSError, IndexError):
                    pass

            mode = "wine"

        elif mode == "auto":
            mode = (
                "wine"
                if executable.suffix.lower() in (".exe", ".bat")
                else "native"
            )

        if mode not in ("wine", "native"):
            raise RuntimeError(
                f"{name} : mode inconnu {mode!r}. "
                "Valeurs possibles : auto, wine, native."
            )

        if not executable.is_file():
            raise RuntimeError(
                f"{name} : exécutable introuvable : {executable}"
            )

        if mode == "wine" and executable.suffix.lower() not in (".exe", ".bat"):
            raise RuntimeError(
                f"{name} : en mode Wine, executable doit désigner "
                f"un fichier .exe ou .bat : {executable}"
            )

        if mode == "wine" and not QUIVER_WINE.is_file():
            raise RuntimeError(
                f"{name} : launcher Wine introuvable : {QUIVER_WINE}"
            )

        # Gestion du launcher Quiver.
        setting_paths = []
        for configured_path in (setting_file, setting_file2):
            if not configured_path:
                setting_paths.append(None)
                continue
            relative_path = Path(configured_path).expanduser()
            if relative_path.is_absolute():
                setting_paths.append(relative_path)
            elif mode == "wine":
                effective_runner = runner or "wine-proton"
                setting_paths.append(
                    Path("/userdata/system/wine-bottles/quiver")
                    / effective_runner
                    / f"{_safe_name(name)}.wine"
                    / "drive_c"
                    / relative_path
                )
            else:
                setting_paths.append((workdir / relative_path).resolve())

        setting_path = setting_paths[0]
        settings_exists = bool(setting_path and setting_path.is_file())
        for destination, configured_preload in zip(
            setting_paths, (preload_file, preload_file2)
        ):
            if not destination:
                if configured_preload:
                    print(
                        "[Quiver] preload ignoré : aucun setting_file configuré",
                        file=sys.stderr,
                        flush=True,
                    )
                continue
            if destination.is_file():
                print(
                    f"[Quiver] preload ignoré : setting_file déjà présent : {destination}",
                    file=sys.stderr,
                    flush=True,
                )
                continue
            if not configured_preload:
                print(
                    f"[Quiver] aucun preload_file configuré pour : {destination}",
                    file=sys.stderr,
                    flush=True,
                )
                continue
            preload_path = QUIVER_PRELOAD_ROOT / Path(configured_preload).name
            print(
                f"[Quiver] copie preload demandée : {preload_path} -> {destination}",
                file=sys.stderr,
                flush=True,
            )
            if not preload_path.is_file():
                print(
                    f"[Quiver] copie preload impossible : source absente : {preload_path}",
                    file=sys.stderr,
                    flush=True,
                )
                _logger.warning(
                    "Quiver : fichier preload introuvable : %s", preload_path
                )
                continue
            try:
                destination.parent.mkdir(parents=True, exist_ok=True)
                if not destination.exists():
                    shutil.copy2(preload_path, destination)
                if destination == setting_path:
                    settings_exists = destination.is_file()
                if destination.is_file():
                    print(
                        f"[Quiver] copie preload réussie : {destination}",
                        file=sys.stderr,
                        flush=True,
                    )
                    _logger.info(
                        "Quiver : configuration initiale install?e : %s",
                        preload_path.name,
                    )
                else:
                    print(
                        f"[Quiver] copie preload terminée mais fichier destination absent : {destination}",
                        file=sys.stderr,
                        flush=True,
                    )
            except OSError as error:
                print(
                    f"[Quiver] copie preload échouée : {preload_path} -> {destination} : {error}",
                    file=sys.stderr,
                    flush=True,
                )
                _logger.error(
                    "Quiver : impossible de copier le preload %s : %s",
                    preload_path,
                    error,
                )

        launcher_quiver = self.config.get(
            "LAUNCHER_QUIVER", "on"
        ).strip().lower()

        launcher_is_on = _is_enabled(launcher_quiver) or force_launcher
        log_launcher_status(launcher_quiver, launcher_is_on, force_launcher)

        normal_app_args = app_args
        if launcher_is_on:
            app_args = launcher_app_args

        if hide_mouse:
            try:
                subprocess.run(["batocera-mouse", "hide"], check=False)
            except OSError as error:
                _logger.warning(
                    "Quiver : impossible de masquer la souris : %s",
                    error,
                )
        elif (
            launcher_is_on
            or rom.name.lower() == "quiver launcher.quiver"
        ):
            subprocess.run(["batocera-mouse", "show"], check=False)

        # Préparer la commande selon le type de jeu.
        env = os.environ.copy()
        enable_zenity_compat(env)
        env_log = {}
        if environment:
            try:
                for assignment in shlex.split(environment):
                    key, separator, value = assignment.partition("=")
                    if not separator or not key:
                        raise ValueError(
                            f"variable d'environnement invalide : {assignment!r}"
                        )
                    if key == "PATH":
                        value = value.replace("${PATH}", env.get("PATH", ""))
                        value = value.replace("$PATH", env.get("PATH", ""))
                    env[key] = value
                    env_log[key] = value
            except ValueError as error:
                raise RuntimeError(
                    f"{name} : champ ENV mal formé dans {rom}: {error}"
                ) from error
        if (mode == "native" and launcher_is_on and "--prepare" in app_args
                and env.get("QUIVER_DKB_PROGRESS") == "1"):
            env["QUIVER_DKB_PLAY_ARGS"] = shlex.join(normal_app_args)
        else:
            env.pop("QUIVER_DKB_PLAY_ARGS", None)
        env["LD_LIBRARY_PATH"] = os.pathsep.join(
            path
            for path in (
                str(QUIVER_LIB_ROOT),
                env.get("LD_LIBRARY_PATH", ""),
            )
            if path
        )

        if mode == "wine":
            env["QUIVER_GAME_NAME"] = _safe_name(name)
        else:
            env.pop("QUIVER_GAME_NAME", None)

        controllers = list(self.controllers)
        env["SDL_GAMECONTROLLERCONFIG"] = (
            generate_sdl_game_controller_config(controllers)
        )
        env["SDL_JOYSTICK_HIDAPI"] = "0"
        if joystick_mouse:
            env["QUIVER_JOYSTICK_MOUSE"] = "1"
            env["QUIVER_JOYSTICK_MOUSE_SPEED"] = joystick_mouse_speed
        else:
            env.pop("QUIVER_JOYSTICK_MOUSE", None)
            env.pop("QUIVER_JOYSTICK_MOUSE_SPEED", None)

        if mode == "wine":
            # Le script Quiver Wine utilisera ce runner pour ce jeu.
            if runner:
                env["QUIVER_WINE_RUNNER"] = runner
            else:
                env.pop("QUIVER_WINE_RUNNER", None)

            # Le préfixe sera géré par Quiver Wine.
            env.pop("WINEPREFIX", None)

        else:
            env.pop("QUIVER_WINE_RUNNER", None)

        # Configuration XDG isolée pour Quiver.
        xdg_config_home = QUIVER_CONFIG_ROOT / "config"
        xdg_data_home = QUIVER_CONFIG_ROOT / "data"
        runtime_dir = QUIVER_CONFIG_ROOT / "runtime"

        xdg_config_home.mkdir(parents=True, exist_ok=True)
        xdg_data_home.mkdir(parents=True, exist_ok=True)
        runtime_dir.mkdir(parents=True, exist_ok=True)
        runtime_dir.chmod(0o700)

        # HOME distinct pour chaque jeu.
        safe_game_name = _safe_name(folder)
        home_dir = QUIVER_CONFIG_ROOT / "wine" / safe_game_name
        home_dir.mkdir(parents=True, exist_ok=True)

        env["HOME"] = str(home_dir)
        env["XDG_CONFIG_HOME"] = str(xdg_config_home)
        env["XDG_DATA_HOME"] = str(xdg_data_home)
        if not env.get("XDG_RUNTIME_DIR"):
            env["XDG_RUNTIME_DIR"] = str(runtime_dir)

        # Construction de la commande de lancement.
        if mode == "wine":
            command = [
                str(QUIVER_WINE),
                "quiver",
                "play",
                str(executable),
                "--",
                *app_args,
            ]

        else:
            command = [
                str(executable),
                *app_args,
            ]

        _run_prelaunch(parser, name, workdir, env)

        # Keep a foreground supervisor alive while the game runs. AppImages can
        # leave child processes behind when their launcher process is stopped.
        game_command = command
        command = [
            sys.executable,
            str(Path(__file__).resolve().parents[1] / "quiver_process.py"),
            "--",
            *command,
        ]
        print(
            f"[Quiver] commande jeu={game_command!r}",
            file=sys.stderr,
            flush=True,
        )
        print(
            f"[Quiver] commande supervisee={command!r}",
            file=sys.stderr,
            flush=True,
        )

        print(
            f"[Quiver] lancement de {name} ({mode}, runner {runner or 'défaut'})",
            file=sys.stderr,
            flush=True,
        )
        print(f"[Quiver] fichier profil={rom}", file=sys.stderr, flush=True)
        print(
            f"[Quiver] executable={executable}, dossier de travail={workdir}",
            file=sys.stderr,
            flush=True,
        )
        print(
            f"[Quiver] arguments du jeu={app_args!r}, commande complète={command!r}",
            file=sys.stderr,
            flush=True,
        )
        print(
            f"[Quiver] variables d'environnement ENV={env_log!r}",
            file=sys.stderr,
            flush=True,
        )
        print(
            "[Quiver] setting_file="
            f"{setting_path or '(non configuré)'} "
            f"(existant={settings_exists}), preload_file="
            f"{preload_file or '(non configuré)'}",
            file=sys.stderr,
            flush=True,
        )
        print(
            f"[Quiver] LD_LIBRARY_PATH={env.get('LD_LIBRARY_PATH', '')}, "
            f"XDG_RUNTIME_DIR={env.get('XDG_RUNTIME_DIR', '')}",
            file=sys.stderr,
            flush=True,
        )

        clear_game_cache(parser, game_path)
        return Command(args=command, env=env)
