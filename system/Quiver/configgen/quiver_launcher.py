import configparser
import stat
import sys
from pathlib import Path


def force_launcher_if_missing(
    parser: configparser.ConfigParser, workdir: Path
) -> bool:
    for key, kind, is_expected in (
        ("force_if_missing", "dossier", stat.S_ISDIR),
        ("force_if_missing_file", "fichier", stat.S_ISREG),
    ):
        value = parser.get("Launcher", key, fallback="").strip()
        if not value:
            continue
        path = Path(value).expanduser()
        if not path.is_absolute():
            path = workdir / path
        try:
            info = path.stat()
        except FileNotFoundError:
            print(
                f"[Quiver] launcher forcé : {kind} absent : {path}",
                file=sys.stderr,
                flush=True,
            )
            return True
        except OSError as error:
            raise RuntimeError(
                f"Quiver : impossible de vérifier le {kind} {path} : {error}"
            ) from error
        if not is_expected(info.st_mode):
            raise RuntimeError(f"Quiver : ce chemin n'est pas un {kind} : {path}")
    return False


def log_launcher_status(setting: str, enabled: bool, forced: bool) -> None:
    print(
        "[Quiver] ============================================================\n"
        "[Quiver] OPTIONS DU LAUNCHER\n"
        f"[Quiver] EmulationStation : {setting}\n"
        f"[Quiver] Forçage (condition absente) : {'oui' if forced else 'non'}\n"
        f"[Quiver] Launcher actif : {'oui' if enabled else 'non'}\n"
        "[Quiver] ============================================================",
        file=sys.stderr,
        flush=True,
    )
