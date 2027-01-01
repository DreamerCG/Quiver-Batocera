import os
import shlex
import subprocess
import sys
from pathlib import Path


ZENITY = Path("/userdata/system/Quiver/bin/zenity-compat/zenity")


def progress_update(line: str) -> tuple[int, str] | None:
    parts = line.strip().split(maxsplit=2)
    if len(parts) != 3 or parts[0] != "progress":
        return None
    try:
        fraction = float(parts[1])
        if not 0 <= fraction <= 1:
            return None
        percentage = min(99, int(fraction * 100))
    except ValueError:
        return None
    return percentage, parts[2]


def main(command: list[str]) -> int:
    if not command:
        print("[Quiver DKB] commande de préparation absente", file=sys.stderr, flush=True)
        return 2
    try:
        dialog = subprocess.Popen(
            [
                str(ZENITY), "--progress", "--title=Installation Donkey Kong Bananza",
                "--text=Préparation en cours…", "--auto-close",
                "--no-cancel", "--modal", "--width=500",
            ],
            stdin=subprocess.PIPE, text=True, encoding="utf-8",
        )
    except OSError as error:
        print(f"[Quiver DKB] fenêtre de progression impossible : {error}", file=sys.stderr, flush=True)
        return 1

    last_error = ""
    dialog_open = True
    try:
        try:
            process = subprocess.Popen(
                command, stdout=subprocess.PIPE, text=True,
                encoding="utf-8", errors="replace", bufsize=1,
            )
        except OSError as error:
            last_error = f"Impossible de démarrer DKB Setup : {error}"
            print(f"[Quiver DKB] {last_error}", file=sys.stderr, flush=True)
            return_code = 1
        else:
            assert process.stdout is not None
            for line in process.stdout:
                print(line, end="", flush=True)
                update = progress_update(line)
                if update is None:
                    if line.strip():
                        last_error = line.strip()
                    continue
                if dialog_open and dialog.stdin is not None:
                    try:
                        dialog.stdin.write(f"{update[0]}\n# {update[1]}\n")
                        dialog.stdin.flush()
                    except (BrokenPipeError, OSError) as error:
                        print(
                            f"[Quiver DKB] fenêtre de progression fermée : {error}",
                            file=sys.stderr, flush=True,
                        )
                        dialog_open = False
            process.stdout.close()
            return_code = process.wait()
        if return_code == 0 and dialog_open and dialog.stdin is not None:
            try:
                dialog.stdin.write("100\n# Installation terminée\n")
                dialog.stdin.flush()
            except (BrokenPipeError, OSError) as error:
                print(f"[Quiver DKB] fenêtre de progression fermée : {error}", file=sys.stderr, flush=True)
    finally:
        if dialog.stdin is not None:
            try:
                dialog.stdin.close()
            except BrokenPipeError:
                pass
        try:
            dialog.wait(timeout=2)
        except subprocess.TimeoutExpired:
            dialog.terminate()
            dialog.wait()

    if return_code:
        message = last_error or f"DKB Setup a échoué (code {return_code}). Consultez les logs Quiver."
        try:
            result = subprocess.run(
                [str(ZENITY), "--error", "--title=Installation Donkey Kong Bananza",
                 "--modal", f"--text={message}"],
                check=False,
            )
            if result.returncode:
                print(f"[Quiver DKB] affichage de l'erreur impossible : code {result.returncode}", file=sys.stderr, flush=True)
        except OSError as error:
            print(f"[Quiver DKB] affichage de l'erreur impossible : {error}", file=sys.stderr, flush=True)
    elif "QUIVER_DKB_PLAY_ARGS" in os.environ:
        try:
            play_command = [command[0], *shlex.split(os.environ["QUIVER_DKB_PLAY_ARGS"])]
        except ValueError as error:
            print(f"[Quiver DKB] arguments du jeu invalides : {error}", file=sys.stderr, flush=True)
            return 2
        print(f"[Quiver DKB] installation terminée, lancement du jeu : {play_command!r}", file=sys.stderr, flush=True)
        try:
            return subprocess.call(play_command)
        except OSError as error:
            print(f"[Quiver DKB] lancement du jeu impossible : {error}", file=sys.stderr, flush=True)
            return 1
    return return_code


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
